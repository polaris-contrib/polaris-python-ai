# Tencent is pleased to support the open source community by making polaris-python-ai available.
#
# Copyright (C) 2026 Tencent. All rights reserved.
#
# Licensed under the BSD 3-Clause License (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# https://opensource.org/licenses/BSD-3-Clause
#
# Unless required by applicable law or agreed to in writing, software distributed
# under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR
# CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""A resilient wrapper around AgentScope's native A2A client."""

import asyncio
import copy
import inspect
import time

from a2a.client.interceptors import ClientCallInterceptor
from polaris.pkg.model.service import InstanceType, RetStatus

from polaris_ai._async import await_completion
from polaris_ai.a2a.chain import CHAIN_HEADERS, get_chain_context
from polaris_ai.a2a.observation import (
    A2ACallObservation,
    A2ACompletionInterceptor,
    bind_a2a_observation,
    classify_a2a_call,
    create_observed_a2a_client,
    reset_a2a_observation,
)
from polaris_ai.a2a.resolver import (
    AgentCardNotFoundError,
    ResolvedAgentCard,
    normalize_protocol_binding,
)
from polaris_ai.log import get_ai_logger
from polaris_ai.metrics import PolarisCallReporter, close_reporter, get_ai_metrics
from polaris_ai.monitoring import is_timeout_error, ret_code_for_status


class _ReplyResponse(ClientCallInterceptor):
    """Track acknowledgments even when AgentScope has no content to yield."""

    def __init__(self):
        self.received = False

    async def before(self, args):
        pass

    async def after(self, args):
        if args.method in ("send_message", "send_message_streaming"):
            self.received = True


class _ChainHeadersInterceptor(ClientCallInterceptor):
    """Replace delegation-chain headers on managed static A2A calls."""

    def __init__(self, holder):
        self._holder = holder

    async def before(self, args):
        chain = self._holder.get("chain")
        if chain is None:
            return
        from a2a.client import ClientCallContext

        parameters = {}
        context = getattr(args, "context", None)
        if context is not None and context.service_parameters:
            parameters.update(context.service_parameters)
        for name in CHAIN_HEADERS:
            for key in [key for key in list(parameters.keys())
                        if str(key).lower() == name.lower()]:
                del parameters[key]
        for name, value in chain.headers().items():
            parameters[name] = value
        state = dict(context.state) if context is not None else {}
        timeout = context.timeout if context is not None else None
        args.context = ClientCallContext(
            state=state, timeout=timeout, service_parameters=parameters,
        )

    async def after(self, args):
        pass


class PolarisA2AAgent:
    """Resolve before each call and rebuild the native client only when needed.

    The wrapper keeps one caller's sticky instance. Every call refreshes the
    selected card through the resolver; when the instance, endpoint or card
    content changes, the native client is replaced. A network failure before
    any protocol response excludes that instance from the replacement attempt
    and rebuilds on a compatible replica. A later call may select it again.
    Business errors and calls already acknowledged by the server are
    propagated without replay.
    """

    def __init__(
        self,
        resolver,
        agent_name: str,
        *,
        agent_factory=None,
        reporter=None,
        caller_service: str = "",
        labels: str = "",
        caller_key: str = "",
        protocol_binding: str = "",
        refresh_interval: float = 0.0,
        reporter_close_timeout: float = 1.0,
        logger=None,
    ):
        if resolver is None:
            raise ValueError("A PolarisA2AResolver is required")
        if not isinstance(agent_name, str) or not agent_name.strip():
            raise ValueError("agent_name is required")
        if not isinstance(refresh_interval, (int, float)) or refresh_interval < 0:
            raise ValueError("refresh_interval must be nonnegative")
        if agent_factory is None:
            from agentscope.agent import A2AAgent

            agent_factory = A2AAgent
        self._resolver = resolver
        self._agent_name = agent_name.strip()
        self._agent_factory = agent_factory
        self._caller_key = caller_key.strip()
        self._protocol_binding = normalize_protocol_binding(protocol_binding)
        self._refresh_interval = float(refresh_interval)
        self._reporter = reporter
        self._owns_reporter = False
        self._reporter_closed = False
        self._reporter_close_timeout = max(0.0, float(reporter_close_timeout))
        self.logger = logger if logger is not None else get_ai_logger("a2a")
        self.metrics = get_ai_metrics()
        if self._reporter is None and getattr(resolver, "consumer", None) is not None:
            self._reporter = PolarisCallReporter(
                resolver.consumer,
                getattr(resolver, "namespace", "default"),
                caller_service=caller_service,
                labels=labels,
            )
            self._owns_reporter = True
        self._agent = None
        self._response = _ReplyResponse()
        self._chain_holder = {"chain": None}
        self._observation_interceptor = A2ACompletionInterceptor()
        self._observation_interceptor_installed = False
        self._observed_httpx_client = None
        self._resolved: ResolvedAgentCard | None = None
        self._resolved_at = 0.0
        self._lock = asyncio.Lock()
        self._closed = False

    @property
    def name(self) -> str:
        return self._agent_name

    @property
    def card(self):
        return None if self._resolved is None else copy.deepcopy(self._resolved.card)

    @property
    def resolved(self) -> ResolvedAgentCard | None:
        return None if self._resolved is None else self._resolved.copy()

    @property
    def agent(self):
        return self._agent

    def _check_open(self):
        if self._closed:
            raise RuntimeError("Polaris A2A agent is closed")

    @staticmethod
    def _is_timeout(error: BaseException) -> bool:
        return is_timeout_error(error)

    @staticmethod
    def _is_retryable(error: BaseException) -> bool:
        if is_timeout_error(error) or isinstance(error, OSError):
            return True
        try:
            from a2a.client.errors import A2AClientError
        except ImportError:
            return False
        return isinstance(error, A2AClientError) and str(error).startswith("Network communication error")

    async def _resolve(self, exclude=frozenset()):
        """Return the resolver's current selection for this wrapper."""
        return await self._resolver.async_resolve_card(
            self._agent_name,
            caller_key=self._caller_key,
            protocol_binding=self._protocol_binding,
            exclude=exclude,
        )

    async def _ensure_agent(self, exclude=frozenset()):
        self._check_open()
        if self._agent is not None:
            now = time.monotonic()
            if (self._refresh_interval > 0
                    and now - self._resolved_at < self._refresh_interval):
                return self._agent
            try:
                resolved = await self._resolve(exclude)
            except AgentCardNotFoundError:
                # Discovery no longer knows a usable instance: an empty or
                # invalid result, every candidate excluded, or an expired
                # fallback. The resolver dropped its selection, so calling
                # the old instance anyway would hide the outage.
                self.logger.warning_throttled(
                    ("refresh-miss", self._agent_name),
                    "No usable A2A instance while refreshing %s; closing the current client",
                    self._agent_name,
                )
                await self._close_agent()
                self._resolved = None
                raise
            if self._resolved is not None and resolved.key == self._resolved.key:
                self._resolved = resolved
                self._resolved_at = time.monotonic()
                return self._agent
            self.logger.info(
                "Switching A2A client after discovery change: name=%s instance=%s "
                "endpoint=%s binding=%s",
                self._agent_name, resolved.instance_id, resolved.endpoint,
                resolved.protocol_binding,
            )
            await self._switch(resolved)
            return self._agent
        resolved = await self._resolve(exclude)
        await self._switch(resolved)
        return self._agent

    def _factory_accepts_client(self) -> bool:
        try:
            signature = inspect.signature(self._agent_factory)
        except (TypeError, ValueError):
            return False
        for parameter in signature.parameters.values():
            if parameter.name == "client" and parameter.kind in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                return True
        return False

    async def _switch(self, resolved: ResolvedAgentCard):
        previous = self._resolved
        state = getattr(self._agent, "state", None) if self._agent is not None else None
        await self._close_agent()
        self._resolved = resolved
        self._resolved_at = time.monotonic()
        self.logger.debug(
            "Creating A2A agent client: name=%s instance=%s endpoint=%s binding=%s",
            self._agent_name, resolved.instance_id, resolved.endpoint,
            resolved.protocol_binding,
        )
        agent = None
        response = _ReplyResponse()
        observed_httpx = None
        interceptor_installed = False
        try:
            if self._factory_accepts_client():
                client, observed_httpx = await create_observed_a2a_client(
                    resolved.client_card(),
                    [
                        response,
                        _ChainHeadersInterceptor(self._chain_holder),
                        self._observation_interceptor,
                    ],
                )
                agent = self._agent_factory(resolved.client_card(), client=client)
                interceptor_installed = True
            else:
                agent = self._agent_factory(resolved.client_card())
                add_interceptor = getattr(
                    getattr(agent, "_client", None), "add_interceptor", None)
                if callable(add_interceptor):
                    # Interceptor sees protocol responses (e.g. a WORKING
                    # task) before AgentScope translates them.
                    await add_interceptor(response)
                    await add_interceptor(_ChainHeadersInterceptor(self._chain_holder))
                    await add_interceptor(self._observation_interceptor)
                    interceptor_installed = True
            if (
                state is not None
                and previous is not None
                and previous.instance_id == resolved.instance_id
                and previous.endpoint == resolved.endpoint
                and previous.protocol_binding == resolved.protocol_binding
                and previous.protocol_version == resolved.protocol_version
                and previous.tenant == resolved.tenant
                and hasattr(agent, "state")
            ):
                # Only the card changed; the remote session endpoint is the same,
                # so keep context_id, the pending task and observed messages.
                agent.state = state
            await agent.__aenter__()
        except BaseException:
            if agent is not None:
                try:
                    await await_completion(agent.aclose())
                except Exception:
                    pass
            if observed_httpx is not None:
                try:
                    await await_completion(observed_httpx.aclose())
                except Exception:
                    pass
            self._agent = None
            self._observed_httpx_client = None
            self._resolved = None
            raise
        self._agent = agent
        self._observed_httpx_client = observed_httpx
        self._observation_interceptor_installed = interceptor_installed
        self._response = response
        self.logger.debug("Created A2A agent client: name=%s", self._agent_name)

    async def _close_agent(self):
        agent = self._agent
        observed_httpx = self._observed_httpx_client
        self._agent = None
        self._observed_httpx_client = None
        if agent is None and observed_httpx is None:
            return
        self.logger.debug("Closing A2A agent client: name=%s", self._agent_name)
        if agent is not None:
            try:
                await await_completion(agent.aclose())
            except Exception as error:
                self.logger.warning_throttled(
                    ("close-client", self._agent_name),
                    "Failed to close A2A agent client: name=%s error=%r",
                    self._agent_name, error,
                )
        if observed_httpx is not None:
            try:
                await await_completion(observed_httpx.aclose())
            except Exception as error:
                self.logger.warning_throttled(
                    ("close-http-client", self._agent_name),
                    "Failed to close A2A HTTP client: name=%s error=%r",
                    self._agent_name, error,
                )

    async def _invalidate_attempt(self, attempt: ResolvedAgentCard | None):
        self._resolver.invalidate(
            self._agent_name,
            caller_key=self._caller_key,
            protocol_binding=self._protocol_binding,
        )

    async def _replace_agent(self, attempt: ResolvedAgentCard | None, observed):
        self.metrics.inc(
            "a2a_retry_total",
            service=self._agent_name,
            binding=self._protocol_binding or "<any>",
        )
        self.logger.warning_throttled(
            ("rebuild", self._agent_name),
            "Rebuilding A2A agent client after network failure: name=%s instance=%s",
            self._agent_name,
            None if attempt is None else attempt.instance_id,
        )
        await self._invalidate_attempt(attempt)
        await self._close_agent()
        self._resolved = None
        excluded = (
            frozenset({attempt.instance_id})
            if attempt is not None else frozenset()
        )
        try:
            await self._ensure_agent(excluded)
        except AgentCardNotFoundError:
            if not excluded:
                raise
            # Every candidate was excluded; allow the failed instance as a
            # last resort instead of failing a single-instance service.
            await self._ensure_agent()
        if observed:
            # The first send consumes these messages. Replay the input, not
            # the previous replica's remote context or pending task IDs.
            await self._agent.observe(observed)

    def _start_attempt(self, agent):
        self._response.received = False
        return list(getattr(getattr(agent, "state", None), "observed_context", None) or ())

    async def reply(self, inputs):
        async with self._lock:
            chain = get_chain_context()
            self._chain_holder["chain"] = None if chain is None else chain.next_hop()
            try:
                return await self._reply_locked(inputs)
            finally:
                self._chain_holder["chain"] = None

    async def reply_stream(self, inputs, *, yield_final_msg: bool = False):
        async with self._lock:
            chain = get_chain_context()
            self._chain_holder["chain"] = None if chain is None else chain.next_hop()
            try:
                async for event in self._reply_stream_locked(
                    inputs, yield_final_msg=yield_final_msg,
                ):
                    yield event
            finally:
                self._chain_holder["chain"] = None

    async def _reply_locked(self, inputs):
        self.logger.debug("Sending non-streaming A2A request: name=%s", self._agent_name)
        agent = await self._ensure_agent()
        observed = self._start_attempt(agent)
        attempt = self._resolved
        started_at = time.monotonic()
        started_ns = time.monotonic_ns()
        observation = A2ACallObservation()
        token = bind_a2a_observation(observation)
        final_message = None
        saw_remote_event = False
        try:
            async for event in agent.reply_stream(inputs, yield_final_msg=True):
                if not _is_local_reply_start_event(event):
                    saw_remote_event = True
                if isinstance(event, _message_type()):
                    final_message = event
            if final_message is None:
                raise RuntimeError("A2A agent did not produce a final message")
        except BaseException as error:
            reset_a2a_observation(token)
            await self._report_call(
                attempt, started_at, started_ns,
                observation=observation, error=error,
            )
            if self._response.received or saw_remote_event or not self._is_retryable(error):
                self.logger.debug(
                    "A2A request failed without retry: name=%s error=%r",
                    self._agent_name, error,
                )
                raise
            await self._replace_agent(attempt, observed)
            retry_started = time.monotonic()
            retry_started_ns = time.monotonic_ns()
            retry_attempt = self._resolved
            retry_observation = A2ACallObservation()
            retry_token = bind_a2a_observation(retry_observation)
            try:
                self.logger.debug("Retrying A2A request: name=%s", self._agent_name)
                reply = await self._agent.reply(inputs)
            except BaseException as retry_error:
                reset_a2a_observation(retry_token)
                await self._report_call(
                    retry_attempt, retry_started, retry_started_ns,
                    observation=retry_observation, error=retry_error,
                )
                raise
            reset_a2a_observation(retry_token)
            await self._report_call(
                retry_attempt, retry_started, retry_started_ns,
                observation=retry_observation, error=None,
            )
            self.logger.debug("Retried A2A request succeeded: name=%s", self._agent_name)
            return reply
        reset_a2a_observation(token)
        await self._report_call(
            attempt, started_at, started_ns,
            observation=observation, error=None,
        )
        self.logger.debug("Completed non-streaming A2A request: name=%s",
                          self._agent_name)
        return final_message

    async def _reply_stream_locked(self, inputs, *, yield_final_msg: bool = False):
        self.logger.debug("Sending streaming A2A request: name=%s", self._agent_name)
        agent = await self._ensure_agent()
        observed = self._start_attempt(agent)
        attempt = self._resolved
        started_at = time.monotonic()
        started_ns = time.monotonic_ns()
        observation = A2ACallObservation()
        token = bind_a2a_observation(observation)
        yielded = False
        succeeded = False
        success_attempt = attempt
        success_started = started_at
        success_started_ns = started_ns
        success_observation = observation
        pending_local = []
        try:
            async for event in agent.reply_stream(inputs, yield_final_msg=yield_final_msg):
                if _is_local_reply_start_event(event):
                    # AgentScope emits this before sending the request.
                    # Buffer it so a retry can emit its own start event.
                    pending_local.append(event)
                    continue
                for item in pending_local:
                    yield item
                pending_local.clear()
                yielded = True
                yield event
            for item in pending_local:
                yield item
            pending_local.clear()
            succeeded = True
        except BaseException as error:
            reset_a2a_observation(token)
            token = None
            if not isinstance(error, (asyncio.CancelledError, GeneratorExit)):
                note = getattr(self._reporter, "note_stream_error", None)
                if callable(note):
                    note()
            await self._report_call(
                attempt, started_at, started_ns,
                observation=observation, error=error,
            )
            if self._response.received or yielded or not self._is_retryable(error):
                self.logger.debug(
                    "A2A stream failed without retry: name=%s yielded=%s error=%r",
                    self._agent_name, yielded, error,
                )
                raise
            await self._replace_agent(attempt, observed)
            retry_attempt = self._resolved
            retry_started = time.monotonic()
            retry_started_ns = time.monotonic_ns()
            retry_observation = A2ACallObservation()
            retry_token = bind_a2a_observation(retry_observation)
            try:
                async for event in self._agent.reply_stream(
                    inputs, yield_final_msg=yield_final_msg,
                ):
                    yield event
            except BaseException as retry_error:
                reset_a2a_observation(retry_token)
                if not isinstance(retry_error, (asyncio.CancelledError, GeneratorExit)):
                    note = getattr(self._reporter, "note_stream_error", None)
                    if callable(note):
                        note()
                await self._report_call(
                    retry_attempt, retry_started, retry_started_ns,
                    observation=retry_observation, error=retry_error,
                )
                raise
            reset_a2a_observation(retry_token)
            succeeded = True
            success_attempt = retry_attempt
            success_started = retry_started
            success_started_ns = retry_started_ns
            success_observation = retry_observation
        finally:
            if succeeded:
                await self._report_call(
                    success_attempt, success_started, success_started_ns,
                    observation=success_observation, error=None,
                )
                self.logger.debug("Completed streaming A2A request: name=%s",
                                  self._agent_name)
            if token is not None:
                reset_a2a_observation(token)

    async def _report_call(
        self,
        attempt: ResolvedAgentCard | None,
        started_at: float,
        started_ns: int,
        *,
        observation,
        error=None,
    ):
        if self._reporter is None or attempt is None:
            return
        status = classify_a2a_call(observation, error)
        if (status == RetStatus.RetFail and error is None
                and not self._observation_interceptor_installed):
            # Custom agent factories without an official A2A client expose
            # no result frames; trust the outer no-error completion instead.
            status = RetStatus.RetSuccess
        http_status = observation.http_status if observation is not None else 0
        operation = (observation.operation if observation is not None else "") or "SendMessage"
        await self._reporter.report(
            service=self._agent_name,
            host=attempt.host,
            port=attempt.port,
            method=operation,
            instance_type=InstanceType.A2A,
            started_at=started_at,
            success=status == RetStatus.RetSuccess,
            timeout=status == RetStatus.RetTimeout,
            ret_code=ret_code_for_status(status, http_status),
            ret_status=status,
            tool_name="",
            http_status=http_status,
            completed_at=time.time(),
            started_ns=started_ns,
        )

    async def observe(self, msgs):
        async with self._lock:
            agent = await self._ensure_agent()
            await agent.observe(msgs)

    async def invalidate(self):
        """Close the current client and make the next call resolve again."""
        async with self._lock:
            self._check_open()
            self.logger.debug("Invalidating A2A agent client: name=%s", self._agent_name)
            await self._close_agent()
            self._resolved = None
            self._resolver.invalidate(
                self._agent_name,
                caller_key=self._caller_key,
                protocol_binding=self._protocol_binding,
            )

    async def aclose(self):
        self._closed = True
        self.logger.debug("Closing A2A agent wrapper: name=%s", self._agent_name)
        try:
            await await_completion(self._close_all())
        finally:
            await self._close_reporter()

    async def _close_reporter(self):
        if self._reporter_closed or not self._owns_reporter or self._reporter is None:
            return
        try:
            self._reporter_closed = await close_reporter(
                self._reporter, self._reporter_close_timeout,
            )
        except Exception as error:
            self.logger.warning_throttled(
                ("close-reporter", self._agent_name),
                "Failed to close A2A call reporter: name=%s error=%r",
                self._agent_name, error,
            )

    async def _close_all(self):
        async with self._lock:
            try:
                await self._close_agent()
                self._resolved = None
            finally:
                await self._resolver.async_close()

    async def __aenter__(self):
        self._check_open()
        return self

    async def __aexit__(self, *_):
        await self.aclose()


def _message_type():
    from agentscope.message import Msg

    return Msg


def _is_local_reply_start_event(event):
    try:
        from agentscope.event import ReplyStartEvent
    except ImportError:
        return False
    return isinstance(event, ReplyStartEvent)
