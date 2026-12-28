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

"""Run-scoped Polaris A2A discovery for native LangGraph applications."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import RLock
from typing import TYPE_CHECKING, Any

from polaris.pkg.model.agent_discovery import agent_discovery_cache_scope

from polaris_ai._async import await_completion
from polaris_ai.metrics import PolarisCallReporter, close_reporter_sync
from polaris_ai.monitoring import stat_reporting_enabled

from .config import PolarisLangGraphConfig
from .context import PolarisLangGraphContext

if TYPE_CHECKING:
    from polaris_ai.a2a import A2AChainContext, AutoDiscoveryRun, StaticAgentTarget
else:
    # LangGraph can introspect this schema even before A2A is installed.
    A2AChainContext = AutoDiscoveryRun = StaticAgentTarget = Any


@dataclass(frozen=True)
class TurnContext:
    """Trusted runtime context for one graph execution."""

    task: str
    static_target: StaticAgentTarget | None
    chain: A2AChainContext
    run: AutoDiscoveryRun | None = field(repr=False)
    skill_snapshot: Any = field(default=None, repr=False)
    mcp_tools: tuple = field(default=(), repr=False)


class PolarisLangGraphAutoDiscovery:
    """Build A2A tools and manage candidate lifetimes over a borrowed Polaris context.

    Bind `tools` to the model and add `tool_node` to a graph with
    `context_schema=TurnContext`. Wrap the entire invocation in `turn()`.
    """

    def __init__(
        self,
        polaris: PolarisLangGraphContext,
        config: PolarisLangGraphConfig,
        *,
        self_service: str = "",
        protocol_binding: str = "",
        static_fallback=None,
        invocation_timeout: float = 30.0,
        reporter=None,
    ):
        polaris._check_open()
        self._polaris = polaris
        self._max_hops = config.a2a_auto_discovery.max_hops
        self._lock = RLock()
        self._closed = False
        self._controller = None
        self._api = None
        self._owned_reporter = None
        self._turns: dict[AutoDiscoveryRun, TurnContext] = {}
        self.tools = ()
        self.tool_node = None
        if not (config.enabled and config.a2a_auto_discovery.enabled):
            return

        try:
            import a2a.client  # noqa: F401
        except ImportError as error:
            raise ImportError(
                "Install polaris-python-ai[langgraph,a2a] to enable LangGraph A2A auto discovery",
            ) from error
        try:
            from ._auto_discovery_tools import build_tools
        except ImportError as error:
            raise ImportError(
                "LangGraph A2A auto discovery requires ToolRuntime. Install "
                "polaris-python-ai[langgraph,a2a] with langgraph-prebuilt>=1.0.2.",
            ) from error
        from polaris.api.agent_discovery import create_agent_discovery_by_context

        from polaris_ai.a2a import HttpClientA2AInvoker, PolarisAutoDiscovery

        self._api = create_agent_discovery_by_context(polaris.context)
        try:
            enabled = stat_reporting_enabled(polaris.context)
            if reporter is None and enabled:
                self._owned_reporter = reporter = PolarisCallReporter(
                    polaris.consumer, polaris.namespace,
                    caller_service=config.caller_service, labels=config.labels,
                )
            self._controller = PolarisAutoDiscovery(
                self._api,
                polaris.namespace,
                max_candidates=config.a2a_auto_discovery.max_candidates,
                max_hops=self._max_hops,
                self_service=self_service,
                protocol_binding=protocol_binding,
                static_fallback=static_fallback,
                invoker=HttpClientA2AInvoker(
                    timeout_seconds=invocation_timeout, reporter=reporter,
                ),
            )
            self.tools, self.tool_node = build_tools(self._controller, self._require_run)
        except BaseException:
            self.close()
            raise

    @contextmanager
    def turn(
        self,
        task: str,
        *,
        static_target: StaticAgentTarget | None = None,
        principal: str = "",
        tenant: str = "",
        caller_key: str = "",
        deadline: float | None = None,
        identity_provider: Callable[[], tuple[str, str]] | None = None,
        skill_snapshot=None,
        mcp_tools=(),
    ) -> Iterator[TurnContext]:
        """Bind the original task and authenticated identity to a single execution.

        The optional deadline is an absolute `time.monotonic()` value.
        Supply a trusted identity_provider when an application's identity can
        change during execution. It is checked along with the connector scope.
        Close the graph iterator before leaving this scope when stopping a stream.
        """
        from polaris_ai.a2a.chain import get_chain_context, new_chain_context

        if identity_provider is not None and not callable(identity_provider):
            raise TypeError("identity_provider must be callable")
        with self._lock:
            self._check_open()
            chain = get_chain_context()
            if chain is None:
                chain = new_chain_context(uuid.uuid4().hex, max_hops=self._max_hops)
            else:
                chain = chain.tightened(self._max_hops)
            run = None
            if self._controller is not None and static_target is None:
                binding = (self._connector_scope(), principal, tenant)
                if identity_provider is not None and identity_provider() != binding[1:]:
                    raise PermissionError("A2A discovery identity changed before turn creation")

                def credentials_current(credential_key):
                    identity = identity_provider() if identity_provider is not None else binding[1:]
                    return (
                        not self._closed and not self._polaris._closed
                        and not self._polaris.context.is_destroy()
                        and self._connector_scope() == binding[0] and identity == binding[1:]
                        and credential_key == binding
                    )

                run = self._controller.new_run(
                    task,
                    chain=chain,
                    credential=binding[0],
                    principal=principal,
                    tenant=tenant,
                    caller_key=caller_key,
                    deadline=deadline,
                    credential_validator=credentials_current,
                )
            turn = TurnContext(task, static_target, chain, run, skill_snapshot, tuple(mcp_tools))
            if run is not None:
                self._turns[run] = turn
        try:
            yield turn
        finally:
            if run is not None:
                with self._lock:
                    self._turns.pop(run, None)
                    self._controller.close_run(run)

    def _connector_scope(self) -> str:
        connector = self._polaris.context.get_config().get_global().get_server_connector()
        return agent_discovery_cache_scope(
            connector.get_token(), connector.get_protocol(), connector.get_addresses(),
        )

    def _require_run(self, turn: TurnContext | None) -> AutoDiscoveryRun:
        with self._lock:
            self._check_open()
            if not isinstance(turn, TurnContext) or turn.run is None:
                raise PermissionError("A2A tools require an active dynamic turn")
            run = turn.run
            if self._turns.get(run) is not turn or not run.active or run.closed:
                raise PermissionError("A2A tools require a turn issued by this adapter")
            if turn.static_target is not None or run.static_matched:
                raise PermissionError("A2A tools require an active dynamic turn")
            if not run.credentials_current():
                self._turns.pop(run)
                self._controller.close_run(run)
                raise PermissionError("A2A discovery identity or connector scope changed")
            return run

    def _check_open(self):
        if self._closed:
            raise RuntimeError("PolarisLangGraphAutoDiscovery is closed")
        self._polaris._check_open()

    def close(self):
        """End active runs and release this adapter's discovery API."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._turns.clear()
            try:
                if self._controller is not None:
                    self._controller.close()
            finally:
                try:
                    if self._api is not None:
                        self._api.close()
                finally:
                    if self._owned_reporter is not None:
                        close_reporter_sync(self._owned_reporter)

    async def aclose(self):
        await await_completion(asyncio.to_thread(self.close))

    async def __aenter__(self):
        return self.__enter__()

    async def __aexit__(self, *_):
        await self.aclose()

    def __enter__(self):
        self._check_open()
        return self

    def __exit__(self, *_):
        self.close()
