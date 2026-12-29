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

"""A Polaris-routed wrapper around LangGraph's native ``RemoteGraph``."""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import aclosing, closing, contextmanager, nullcontext
from contextvars import ContextVar
from urllib.parse import urlsplit

from polaris.pkg.model.service import InstanceType, RetStatus

from polaris_ai._async import await_completion
from polaris_ai.log import get_ai_logger
from polaris_ai.metrics import (
    PolarisCallReporter,
    close_reporter,
    close_reporter_sync,
)
from polaris_ai.monitoring import (
    is_timeout_error,
    ret_code_for_status,
    stat_reporting_enabled,
)

_run_observation = ContextVar("polaris_langgraph_run_observation", default=None)
_RUN_STREAM_PATH = re.compile(r"(?:/threads/[^/]+)?/runs/stream/?")
_END = object()


class _RunObservation:
    def __init__(self, endpoint):
        self.base_path = urlsplit(endpoint.url).path.rstrip("/")
        self.started_ns = time.monotonic_ns()
        self.http_status = 0

    @contextmanager
    def active(self):
        token = _run_observation.set(self)
        try:
            yield
        finally:
            _run_observation.reset(token)

    def observe(self, response, request):
        if self.http_status or request.method != "POST":
            return
        path = request.url.path
        if path.startswith(self.base_path) and _RUN_STREAM_PATH.fullmatch(
            path[len(self.base_path):],
        ):
            self.http_status = response.status_code

    def status_from_error(self, error):
        seen = set()
        while error is not None and not self.http_status and id(error) not in seen:
            seen.add(id(error))
            response = getattr(error, "response", None)
            if response is not None:
                try:
                    request = response.request
                except (AttributeError, RuntimeError):
                    request = getattr(error, "request", None)
                if request is not None:
                    self.observe(response, request)
            error = error.__cause__ or error.__context__


def _observe_run_response(response):
    observation = _run_observation.get()
    if observation is not None:
        observation.observe(response, response.request)


async def _observe_async_run_response(response):
    _observe_run_response(response)


class PolarisRemoteGraph:
    """Resolve a graph endpoint from Polaris and invoke LangGraph's RemoteGraph.

    Each call refreshes discovery. The native client is reused while the selected
    URL is unchanged and rebuilt after failover. The supplied resolver remains
    borrowed unless ``owns_resolver=True``.
    """

    def __init__(
        self,
        resolver,
        graph_id: str,
        *,
        service: str = "",
        graph_factory=None,
        api_key: str = "",
        headers: dict[str, str] | None = None,
        reporter=None,
        caller_service: str = "",
        labels: str = "",
        owns_resolver: bool = False,
        reporter_close_timeout: float = 1.0,
        logger=None,
    ):
        if resolver is None:
            raise ValueError("A PolarisLangGraphResolver is required")
        if not isinstance(graph_id, str) or not graph_id.strip():
            raise ValueError("graph_id is required")
        self.graph_id = graph_id.strip()
        self.service = service.strip() or self.graph_id
        self._resolver = resolver
        self._graph_factory = graph_factory
        self._api_key = api_key
        self._headers = dict(headers or {})
        self._owns_resolver = owns_resolver
        self._graph = None
        self._graph_url = ""
        self._closed = False
        self.logger = logger if logger is not None else get_ai_logger("langgraph")
        self._reporter = reporter
        self._owns_reporter = False
        self._reporter_closed = False
        self._reporter_close_timeout = max(0.0, float(reporter_close_timeout))
        consumer = getattr(resolver, "consumer", None)
        context = getattr(consumer, "context", None)
        enabled = context is None or stat_reporting_enabled(context)
        if self._reporter is None and consumer is not None and enabled:
            self._reporter = PolarisCallReporter(
                consumer,
                getattr(resolver, "namespace", "default"),
                caller_service=caller_service,
                labels=labels,
                logger=self.logger,
            )
            self._owns_reporter = True

    def _check_open(self):
        if self._closed:
            raise RuntimeError("Polaris remote graph is closed")

    @staticmethod
    def _native_type():
        try:
            try:
                from langgraph.pregel.remote import RemoteGraph
            except ImportError:
                from langgraph.pregel import RemoteGraph
        except ImportError as error:
            raise ImportError(
                "LangGraph integration requires "
                "pip install 'polaris-python-ai[langgraph]'."
            ) from error
        return RemoteGraph

    def _select_graph(self, endpoint):
        if self._graph is not None and self._graph_url == endpoint.url:
            return self._graph, None
        factory = self._graph_factory or self._native_type()
        self.logger.debug(
            "Creating LangGraph client: graph=%s service=%s url=%s",
            self.graph_id,
            self.service,
            endpoint.url,
        )
        previous = self._graph
        self._graph = factory(
            self.graph_id,
            url=endpoint.url,
            api_key=self._api_key or None,
            headers=self._headers or None,
        )
        if self._reporter is not None:
            for name, hook in (("sync_client", _observe_run_response),
                               ("client", _observe_async_run_response)):
                sdk_client = getattr(self._graph, name, None)
                http_client = getattr(getattr(sdk_client, "http", None), "client", None)
                hooks = getattr(http_client, "event_hooks", None)
                if hooks is not None and hook not in hooks["response"]:
                    hooks["response"].append(hook)
        self._graph_url = endpoint.url
        return self._graph, previous

    @staticmethod
    def _close_sync_graph(graph):
        client = getattr(graph, "sync_client", None)
        close = getattr(client, "close", None)
        if callable(close):
            close()

    @staticmethod
    async def _close_async_graph(graph):
        client = getattr(graph, "client", None)
        close = getattr(client, "aclose", None)
        if callable(close):
            await close()
        sync_client = getattr(graph, "sync_client", None)
        sync_close = getattr(sync_client, "close", None)
        if callable(sync_close):
            await await_completion(asyncio.to_thread(sync_close))

    @property
    def remote_graph(self):
        return self._graph

    def invoke(self, input, config=None, **kwargs):
        """Execute a synchronous graph call and report its Polaris outcome."""
        self._check_open()
        endpoint = self._resolver.resolve(self.graph_id, self.service)
        graph, previous = self._select_graph(endpoint)
        if previous is not None:
            self._close_sync_graph(previous)
        observation = _RunObservation(endpoint)
        error = None
        try:
            with observation.active():
                return graph.invoke(input, config, **kwargs)
        except BaseException as failure:
            error = failure
            raise
        finally:
            self._report_sync(endpoint, observation, "langgraph.invoke", error)

    async def ainvoke(self, input, config=None, **kwargs):
        """Execute an asynchronous graph call and report its Polaris outcome."""
        self._check_open()
        endpoint = await self._resolver.async_resolve(self.graph_id, self.service)
        graph, previous = self._select_graph(endpoint)
        if previous is not None:
            await self._close_async_graph(previous)
        observation = _RunObservation(endpoint)
        error = None
        try:
            with observation.active():
                return await graph.ainvoke(input, config, **kwargs)
        except BaseException as failure:
            error = failure
            raise
        finally:
            await self._report(endpoint, observation, "langgraph.invoke", error)

    def stream(self, input, config=None, **kwargs):
        """Stream a synchronous graph call and report its outcome once."""
        self._check_open()
        endpoint = self._resolver.resolve(self.graph_id, self.service)
        graph, previous = self._select_graph(endpoint)
        if previous is not None:
            self._close_sync_graph(previous)
        observation = _RunObservation(endpoint)
        error = None
        try:
            chunks = iter(graph.stream(input, config, **kwargs))
            with closing(chunks) if hasattr(chunks, "close") else nullcontext(chunks):
                while True:
                    with observation.active():
                        chunk = next(chunks, _END)
                    if chunk is _END:
                        break
                    yield chunk
        except BaseException as failure:
            error = failure
            raise
        finally:
            self._report_sync(endpoint, observation, "langgraph.stream", error)

    async def astream(self, input, config=None, **kwargs):
        """Stream an asynchronous graph call and report its outcome once."""
        self._check_open()
        endpoint = await self._resolver.async_resolve(self.graph_id, self.service)
        graph, previous = self._select_graph(endpoint)
        if previous is not None:
            await self._close_async_graph(previous)
        observation = _RunObservation(endpoint)
        error = None
        try:
            chunks = aiter(graph.astream(input, config, **kwargs))
            async with aclosing(chunks) if hasattr(chunks, "aclose") else nullcontext(chunks):
                while True:
                    with observation.active():
                        chunk = await anext(chunks, _END)
                    if chunk is _END:
                        break
                    yield chunk
        except BaseException as failure:
            error = failure
            raise
        finally:
            await self._report(endpoint, observation, "langgraph.stream", error)

    @staticmethod
    def _report_fields(endpoint, observation, method, error):
        completed_at = time.time()
        delay_ns = max(1, time.monotonic_ns() - observation.started_ns)
        if error is None:
            status = RetStatus.RetSuccess
        elif isinstance(error, (asyncio.CancelledError, GeneratorExit)):
            status = RetStatus.RetUnknown
        elif is_timeout_error(error):
            status = RetStatus.RetTimeout
        else:
            status = RetStatus.RetFail
        observation.status_from_error(error)
        return dict(
            service=endpoint.service,
            host=endpoint.host,
            port=endpoint.port,
            method=method,
            instance_type=InstanceType.AGENT,
            started_at=observation.started_ns / 1_000_000_000,
            success=status == RetStatus.RetSuccess,
            timeout=status == RetStatus.RetTimeout,
            ret_code=ret_code_for_status(status, observation.http_status),
            ret_status=status,
            http_status=observation.http_status,
            completed_at=completed_at,
            delay_ns=delay_ns,
        )

    def _report_sync(self, endpoint, observation, method, error):
        if self._reporter is not None:
            try:
                self._reporter.report_sync(**self._report_fields(endpoint, observation, method, error))
            except Exception as failure:
                self._warn_report_failure(failure)

    async def _report(self, endpoint, observation, method, error):
        if self._reporter is not None:
            try:
                await self._reporter.report(**self._report_fields(endpoint, observation, method, error))
            except Exception as failure:
                self._warn_report_failure(failure)

    def _warn_report_failure(self, failure):
        self.logger.warning_throttled(
            ("report", self.graph_id),
            "Failed to report LangGraph call: graph=%s error=%r",
            self.graph_id, failure,
        )

    def invalidate(self):
        """Force endpoint discovery and native-client recreation on the next call."""
        self._graph = None
        self._graph_url = ""
        self._resolver.invalidate(self.graph_id, self.service)

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._close_sync_graph(self._graph)
            self._graph = None
            self._graph_url = ""
            if self._owns_resolver:
                self._resolver.close()
        finally:
            self._close_reporter_sync()

    async def aclose(self):
        if self._closed:
            return
        self._closed = True
        await await_completion(self._release_async())

    async def _release_async(self):
        graph = self._graph
        self._graph = None
        self._graph_url = ""
        try:
            await self._close_async_graph(graph)
        finally:
            try:
                if self._owns_resolver:
                    await self._resolver.async_close()
            finally:
                await self._close_reporter()

    def _close_reporter_sync(self):
        if self._reporter_closed or not self._owns_reporter or self._reporter is None:
            return
        try:
            self._reporter_closed = close_reporter_sync(
                self._reporter, self._reporter_close_timeout,
            )
        except Exception as error:
            self.logger.warning_throttled(
                ("close-reporter", self.graph_id),
                "Failed to close LangGraph call reporter: graph=%s error=%r",
                self.graph_id, error,
            )

    async def _close_reporter(self):
        if self._reporter_closed or not self._owns_reporter or self._reporter is None:
            return
        try:
            self._reporter_closed = await close_reporter(
                self._reporter, self._reporter_close_timeout,
            )
        except Exception as error:
            self.logger.warning_throttled(
                ("close-reporter", self.graph_id),
                "Failed to close LangGraph call reporter: graph=%s error=%r",
                self.graph_id, error,
            )

    def __enter__(self):
        self._check_open()
        return self

    def __exit__(self, *_):
        self.close()

    async def __aenter__(self):
        self._check_open()
        return self

    async def __aexit__(self, *_):
        await self.aclose()
