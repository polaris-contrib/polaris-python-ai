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

"""Polaris discovery and contract filtering for AgentScope MCP clients."""

from __future__ import annotations

import asyncio
import re
import time
import types
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager

from pydantic import PrivateAttr

try:
    import httpx2
    from agentscope.mcp import HttpMCPConfig, MCPClient
    from agentscope.message import ToolResultState
    from agentscope.tool import ToolBase
    from mcp.client.sse import sse_client
    from mcp.client.streamable_http import streamable_http_client
except ImportError as error:
    raise ImportError(
        "Polaris MCP support requires pip install 'polaris-python-ai[mcp]'."
    ) from error

from polaris.api.consumer import ConsumerAPI
from polaris.pkg.model.service import InstanceType, RetStatus

from polaris_ai._async import await_completion, drain_task
from polaris_ai._mcp import (
    MCP_ENDPOINT_PATH,
    MCP_PROTOCOL_VERSION,
    MCP_PROTOCOLS,
    MCP_SCHEME,
    MCP_SERVER_NAME,
    MCP_SSE,
    MCP_STREAMABLE_HTTP,
    IncompatibleMCPToolsError,
    MCPClientPool,
    MCPResolver,
    MCPServiceClient,
    _client_name,
    is_connection_error,
    mcp_endpoint,
    tool_signature,
)
from polaris_ai._mcp_observation import (
    MCPCallObservation,
    ToolCallObservingTransport,
    bind_mcp_observation,
    reset_mcp_observation,
)
from polaris_ai.agentscope._mcp_compat import (
    DEFAULT_SSE_READ_TIMEOUT,
    DEFAULT_TIMEOUT,
    create_http_client,
    install_observing_transport,
)
from polaris_ai.log import get_ai_logger
from polaris_ai.metrics import PolarisCallReporter, close_reporter
from polaris_ai.monitoring import (
    ToolLabelLimiter,
    is_timeout_error,
    ret_code_for_status,
)

__all__ = [
    "MCP_DEFAULT_SSE_READ_TIMEOUT",
    "MCP_DEFAULT_TIMEOUT",
    "MCP_ENDPOINT_PATH",
    "MCP_PROTOCOL_VERSION",
    "MCP_PROTOCOLS",
    "MCP_SCHEME",
    "MCP_SERVER_NAME",
    "MCP_SSE",
    "MCP_STREAMABLE_HTTP",
    "IncompatibleMCPToolsError",
    "PolarisMCPClient",
    "PolarisMCPClientPool",
    "PolarisMCPResolver",
    "PolarisMCPToolkitClient",
    "PolarisStdioMCPClient",
    "is_connection_error",
    "mcp_endpoint",
    "tool_signature",
]

MCP_DEFAULT_TIMEOUT = DEFAULT_TIMEOUT
MCP_DEFAULT_SSE_READ_TIMEOUT = DEFAULT_SSE_READ_TIMEOUT
_compat_logger = get_ai_logger("mcp")

class _ReportedStream:
    """Own one Tool stream reference from call return through explicit close."""

    def __init__(self, source, report, release, observation=None):
        self._source = source
        self._report = report
        self._release = release
        self._observation = observation
        self._iterator = None
        self._closed = False
        self._completed = False
        self._final_state = None
        self._final_error = False

    def __aiter__(self):
        return self

    def _track(self, chunk):
        if getattr(chunk, "is_last", False):
            self._completed = True
            self._final_state = getattr(chunk, "state", None)
            self._final_error = bool(
                getattr(chunk, "is_error", False)
                or getattr(chunk, "isError", False)
            )
        return chunk

    async def _run(self, method, *args):
        if self._closed:
            raise StopAsyncIteration
        if self._iterator is None:
            self._iterator = self._source.__aiter__()
        token = (bind_mcp_observation(self._observation)
                 if self._observation is not None else None)
        try:
            chunk = await getattr(self._iterator, method)(*args)
        except StopAsyncIteration:
            await self._finish(exhausted=True)
            raise
        except BaseException as error:
            await self._finish(error=error)
            raise
        finally:
            if token is not None:
                reset_mcp_observation(token)
        return self._track(chunk)

    async def __anext__(self):
        return await self._run("__anext__")

    async def asend(self, value):
        return await self._run("asend", value)

    async def athrow(self, *args):
        return await self._run("athrow", *args)

    async def aclose(self):
        await self._finish()

    async def _finish(self, *, error=None, exhausted=False):
        if self._closed:
            return
        self._closed = True
        try:
            if error is not None:
                if isinstance(error, asyncio.CancelledError):
                    await self._report(success=False, ret_status=RetStatus.RetUnknown)
                else:
                    await self._report(
                        success=False,
                        timeout=is_timeout_error(error),
                        stream_error=True,
                    )
            elif exhausted:
                success = (
                    self._completed
                    and not self._final_error
                    and self._final_state not in (
                        ToolResultState.ERROR,
                        ToolResultState.INTERRUPTED,
                        ToolResultState.DENIED,
                    )
                )
                await self._report(
                    success=success,
                    ret_status=RetStatus.RetSuccess if success else RetStatus.RetFail,
                )
            else:
                await self._report(success=False, ret_status=RetStatus.RetUnknown)
        finally:
            try:
                await await_completion(self._source.aclose())
            finally:
                await self._release()


class PolarisMCPClient(MCPClient):
    """AgentScope MCP client that reports successful and failed Tool calls."""

    _polaris_reporter = PrivateAttr(default=None)
    _polaris_service = PrivateAttr(default="")
    _polaris_host = PrivateAttr(default="")
    _polaris_port = PrivateAttr(default=0)
    _polaris_instance_id = PrivateAttr(default="")
    _polaris_calls = PrivateAttr(default=0)
    _polaris_retired = PrivateAttr(default=False)
    _polaris_tool_limiter = PrivateAttr(default=None)
    _polaris_owns_reporter = PrivateAttr(default=True)
    _polaris_reporter_close_timeout = PrivateAttr(default=1.0)
    _polaris_reporter_released = PrivateAttr(default=False)

    def __init__(
        self,
        *,
        reporter=None,
        service: str,
        host: str,
        port: int,
        instance_id: str = "",
        tool_label_limiter=None,
        owns_reporter: bool = True,
        reporter_close_timeout: float = 1.0,
        **data,
    ):
        super().__init__(**data)
        self._polaris_reporter = reporter
        self._polaris_service = service
        self._polaris_host = host
        self._polaris_port = port
        self._polaris_instance_id = instance_id
        self._polaris_tool_limiter = tool_label_limiter
        self._polaris_owns_reporter = bool(owns_reporter)
        self._polaris_reporter_close_timeout = max(0.0, float(reporter_close_timeout))
        self._polaris_reporter_released = False

    def _create_polaris_http_client(self, headers=None, timeout=None, auth=None):
        kwargs = {"headers": headers, "timeout": timeout}
        if auth is not None:
            kwargs["auth"] = auth
        client, surface = create_http_client(**kwargs)
        if client is None:
            if timeout is None:
                timeout = httpx2.Timeout(
                    surface.default_timeout,
                    read=surface.default_sse_read_timeout,
                )
            fallback_kwargs = {"timeout": timeout}
            if headers is not None:
                fallback_kwargs["headers"] = headers
            if auth is not None:
                fallback_kwargs["auth"] = auth
            client = httpx2.AsyncClient(**fallback_kwargs)
        if surface.issues:
            _compat_logger.warning_throttled(
                "mcp-observation-private-surface",
                "MCP HTTP status observation uses private AgentScope/MCP surfaces "
                "(agentscope=%s mcp=%s): %s",
                surface.agentscope_version, surface.mcp_version,
                "; ".join(surface.issues),
            )
        installed, issue = install_observing_transport(
            client, ToolCallObservingTransport,
        )
        if not installed:
            _compat_logger.warning_throttled(
                "mcp-observation-transport-unavailable",
                "MCP HTTP status observation is disabled: %s", issue,
            )
        return client

    def _create_http_client(self):
        """Create the HTTP transport with tools/call status observation."""
        config = self.mcp_config
        if self._is_sse:
            return sse_client(
                url=config.url,
                headers=config.headers,
                timeout=config.timeout,
                httpx_client_factory=self._create_polaris_http_client,
            )
        return self._create_streamable_http_client()

    @asynccontextmanager
    async def _create_streamable_http_client(self):
        config = self.mcp_config
        client = self._create_polaris_http_client(
            headers=config.headers,
            timeout=(
                httpx2.Timeout(config.timeout)
                if config.timeout is not None else None
            ),
        )
        self._static_headers = httpx2.Headers(client.headers)
        client.headers.update(self._runtime_headers)
        self._http_client = client
        try:
            async with client:
                async with streamable_http_client(
                    url=config.url,
                    http_client=client,
                ) as transport:
                    yield transport
        finally:
            if self._http_client is client:
                self._http_client = None

    async def close(self, ignore_errors: bool = True) -> None:
        try:
            return await super().close(ignore_errors=ignore_errors)
        finally:
            await self._polaris_close_reporter()

    async def _polaris_close_reporter(self):
        """Release one owned reporter without blocking the event loop."""
        if self._polaris_reporter_released:
            return
        if not self._polaris_owns_reporter or self._polaris_reporter is None:
            self._polaris_reporter_released = True
            return
        try:
            self._polaris_reporter_released = await close_reporter(
                self._polaris_reporter, self._polaris_reporter_close_timeout,
            )
        except Exception as error:
            _compat_logger.warning_throttled(
                ("close-reporter", self._polaris_service),
                "Failed to close MCP call reporter: service=%s error=%r",
                self._polaris_service, error,
            )

    async def get_tool(self, name: str):
        tool = await super().get_tool(name)
        reporter = self._polaris_reporter
        if reporter is None:
            return tool
        original = tool.call
        limiter = self._polaris_tool_limiter
        if limiter is None:
            limiter = ToolLabelLimiter()
            self._polaris_tool_limiter = limiter
        tool_label = limiter.normalize(name)

        async def report(*, started_at, started_ns, observation, success,
                         timeout=False, ret_status=None):
            if ret_status is None:
                ret_status = RetStatus.RetSuccess if success else (
                    RetStatus.RetTimeout if timeout else RetStatus.RetFail
                )
            http_status = observation.http_status if observation is not None else 0
            await reporter.report(
                service=self._polaris_service,
                host=self._polaris_host,
                port=self._polaris_port,
                method="tools/call",
                instance_type=InstanceType.MCP,
                started_at=started_at,
                success=ret_status == RetStatus.RetSuccess,
                ret_code=ret_code_for_status(ret_status, http_status),
                timeout=ret_status == RetStatus.RetTimeout,
                ret_status=ret_status,
                tool_name=tool_label,
                http_status=http_status,
                completed_at=time.time(),
                started_ns=started_ns,
            )

        async def reported_call(_tool, **kwargs):
            self._polaris_calls += 1
            started_at = time.monotonic()
            observation = MCPCallObservation(name)
            started_ns = observation.started_ns
            token = bind_mcp_observation(observation)
            try:
                result = await original(**kwargs)
            except BaseException as error:
                reset_mcp_observation(token)
                await report(
                    started_at=started_at,
                    started_ns=started_ns,
                    observation=observation,
                    success=False,
                    timeout=is_timeout_error(error),
                    ret_status=(RetStatus.RetUnknown
                                if isinstance(error, asyncio.CancelledError) else None),
                )
                await self._polaris_release()
                raise
            reset_mcp_observation(token)

            if isinstance(result, AsyncGenerator):
                async def report_stream(*, success, timeout=False, ret_status=None,
                                        stream_error=False):
                    if stream_error:
                        note = getattr(reporter, "note_stream_error", None)
                        if callable(note):
                            note()
                    await report(
                        started_at=started_at,
                        started_ns=started_ns,
                        observation=observation,
                        success=success,
                        timeout=timeout,
                        ret_status=ret_status,
                    )

                return _ReportedStream(
                    result,
                    report_stream,
                    self._polaris_release,
                    observation,
                )

            success = getattr(result, "state", None) not in (
                ToolResultState.ERROR,
                ToolResultState.INTERRUPTED,
                ToolResultState.DENIED,
            )
            if getattr(result, "is_error", False) or getattr(result, "isError", False):
                success = False
            await report(
                started_at=started_at,
                started_ns=started_ns,
                observation=observation,
                success=success,
                ret_status=RetStatus.RetSuccess if success else RetStatus.RetFail,
            )
            await self._polaris_release()
            return result

        tool.call = types.MethodType(reported_call, tool)
        return tool

    async def _polaris_release(self):
        """Release one call and close a retired client after its last call."""
        self._polaris_calls -= 1
        if self._polaris_retired and self._polaris_calls <= 0:
            try:
                await self.close()
            except Exception:
                pass

    async def list_all_raw_tools(self):
        """List the unfiltered Tool definitions without changing the client."""
        await self.list_raw_tools()
        # AgentScope populates the raw cache before applying its filters.
        return list(self._cached_tools or ())


class PolarisMCPResolver(MCPResolver):
    """Resolve MCP instances and compose native AgentScope MCP clients."""

    def __init__(self, sdk_context, namespace="default", *, client_factory=PolarisMCPClient,
                 **options):
        super().__init__(sdk_context, namespace, **options)
        self.client_factory = client_factory

    def _create_consumer(self, sdk_context):
        return ConsumerAPI(sdk_context)

    async def async_create_client(
        self,
        service: str,
        *,
        protocol_version: str | None = None,
        scheme: str | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        filter_contract: bool | None = None,
    ):
        instances = await self.async_candidates(
            service,
            protocol_version=(
                self.protocol_version if protocol_version is None else protocol_version
            ),
        )
        if not instances:
            raise LookupError(f"No healthy MCP instance for {self.namespace}/{service}")
        self.logger.debug(
            "Selecting MCP instance: service=%s host=%s port=%s",
            service, instances[0].get_host(), instances[0].get_port(),
        )
        return await self.async_client_for_instance(
            service,
            instances[0],
            scheme=self.scheme if scheme is None else scheme,
            headers=self.headers if headers is None else headers,
            timeout=self.timeout if timeout is None else timeout,
            filter_contract=(
                self.filter_contract if filter_contract is None else filter_contract
            ),
        )

    async def async_client_for_instance(
        self,
        service: str,
        instance,
        *,
        scheme: str = "",
        headers: dict[str, str] | None = None,
        timeout: float | None = 30.0,
        filter_contract: bool = True,
        disabled_tools: list[str] | None = None,
        reporter: PolarisCallReporter | None = None,
    ):
        url, port, protocol = mcp_endpoint(instance, scheme)
        self.logger.debug(
            "Creating MCP client: service=%s endpoint=%s protocol=%s stateful=%s",
            service, url, protocol, protocol == MCP_SSE,
        )
        if disabled_tools is None:
            if filter_contract:
                disabled = await self.async_disabled_tools(
                    service,
                    protocol=protocol,
                    version=instance.get_version(),
                )
            else:
                disabled = []
        else:
            disabled = list(disabled_tools)
        owns_reporter = reporter is None
        if reporter is None:
            reporter = self.create_reporter()
        client = self.client_factory(
            name=_client_name(service),
            is_stateful=protocol == MCP_SSE,
            mcp_config=HttpMCPConfig(url=url, headers=headers, timeout=timeout),
            disable_tools=disabled or None,
            reporter=reporter,
            service=service,
            host=instance.get_host(),
            port=port,
            instance_id=instance.get_id(),
            tool_label_limiter=self._tool_label_limiter,
        )
        if isinstance(client, PolarisMCPClient):
            client._polaris_owns_reporter = owns_reporter
            client._polaris_reporter_close_timeout = self.reporter_close_timeout
        try:
            if client.is_stateful:
                await client.connect()
        except BaseException:
            try:
                await await_completion(client.close())
            except BaseException:
                pass
            raise
        return client

    async def async_create_toolkit_client(
        self,
        service: str,
        **client_options,
    ) -> "PolarisMCPToolkitClient":
        """Create a stable logical client that owns its own watched pool."""
        pool = PolarisMCPClientPool(self, service, **client_options)
        await pool.start()
        return pool.toolkit_client(owned=True)


class _StableMCPTool(ToolBase):
    """Toolkit-visible Tool that keeps working across replica switches."""

    is_mcp = True
    is_state_injected = False

    def __init__(self, client: "PolarisMCPToolkitClient", tool):
        super().__init__()
        self._client = client
        self._tool_name = tool.name
        self.mcp_name = client.name
        sanitized = re.sub(r"[^a-zA-Z0-9_-]", "x", tool.name)
        self.name = f"mcp__{client.name}__{sanitized}"
        self.update(tool)

    def update(self, tool):
        self.description = tool.description or ""
        schema = dict(tool.input_schema) if tool.input_schema else {}
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        schema.setdefault("required", [])
        self.input_schema = schema
        self.is_read_only = bool(
            tool.annotations and tool.annotations.read_only_hint
        )
        self.is_concurrency_safe = False
        self.is_external_tool = False

    async def call(self, **kwargs):
        return await self._client.call_tool(self._tool_name, kwargs)

    async def check_permissions(self, *_args, **_kwargs):
        return await self._client.check_tool_permissions(self._tool_name)


class _ToolkitStream:
    """Own one logical Tool stream and retire its replica on transport errors."""

    def __init__(self, client, source, physical):
        self._client = client
        self._source = source
        self._physical = physical
        self._iterator = None
        self._active = False
        self._closed = False

    def __aiter__(self):
        return self

    def _start(self):
        if self._iterator is None:
            self._iterator = self._source.__aiter__()
            self._client._active_calls += 1
            self._active = True
        return self._iterator

    async def _run(self, method, *args):
        if self._closed:
            raise StopAsyncIteration
        iterator = self._start()
        try:
            return await getattr(iterator, method)(*args)
        except StopAsyncIteration:
            await self._finish()
            raise
        except Exception as error:
            try:
                await self._client._handle_tool_failure(self._physical, error)
            finally:
                await self._finish()
            raise
        except BaseException:
            await self._finish()
            raise

    async def __anext__(self):
        return await self._run("__anext__")

    async def asend(self, value):
        return await self._run("asend", value)

    async def athrow(self, *args):
        return await self._run("athrow", *args)

    async def aclose(self):
        await self._finish()

    async def _finish(self):
        if self._closed:
            return
        self._closed = True
        try:
            close = getattr(self._source, "aclose", None)
            if close is not None:
                await await_completion(close())
        finally:
            if self._active:
                self._client._active_calls -= 1
                self._active = False


class PolarisMCPToolkitClient(MCPServiceClient):
    """A stable AgentScope Toolkit that follows compatible MCP replicas."""

    def _rebuild_tools(self, tools):
        by_name = {tool.name: tool for tool in tools}
        for name in list(self._tools):
            if name not in by_name:
                # Disabled by a contract refresh; an already published Tool
                # object stays refused in call_tool().
                del self._tools[name]
        for name, tool in by_name.items():
            stable = self._tools.get(name)
            if stable is None:
                self._tools[name] = _StableMCPTool(self, tool)
            else:
                stable.update(tool)

    async def call_tool(self, name: str, kwargs: dict):
        self._active_calls += 1
        self._last_access = time.monotonic()
        client = None
        try:
            client = await self._ensure()
            self._check_tool_enabled(client, name)
            tool = await client.get_tool(name)
            result = await tool.call(**kwargs)
        except Exception as error:
            if client is not None:
                await self._handle_tool_failure(client, error)
            raise
        finally:
            self._active_calls -= 1
        if not isinstance(result, AsyncGenerator):
            return result
        return _ToolkitStream(self, result, client)

    async def check_tool_permissions(self, name: str):
        client = await self._ensure()
        self._check_tool_enabled(client, name)
        tool = await client.get_tool(name)
        return await tool.check_permissions()



class PolarisMCPClientPool(MCPClientPool):
    """A watched MCP pool with AgentScope Toolkit clients."""

    def toolkit_client(self, *, owned: bool = False, logger=None) -> PolarisMCPToolkitClient:
        return self.service_client(PolarisMCPToolkitClient, owned=owned, logger=logger)


class PolarisStdioMCPClient:
    """Owns one local stdio MCP subprocess and its startup timeout.

    A local stdio server is not a Polaris network instance: no service
    registration, discovery or call reporting is created for it. The caller
    owns the process through ``connect``/``close`` and may cancel either.
    """

    def __init__(
        self,
        *,
        name: str,
        command: str,
        args: Sequence[str] = (),
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        startup_timeout: float = 30.0,
        execution_timeout: float | None = None,
        logger=None,
    ):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("stdio MCP name is required")
        if not isinstance(command, str) or not command.strip():
            raise ValueError("stdio MCP command is required")
        if not isinstance(startup_timeout, (int, float)) or startup_timeout <= 0:
            raise ValueError("startup_timeout must be a positive number")
        from agentscope.mcp import MCPClient, StdioMCPConfig

        self.name = name
        self.is_stateful = True
        self.startup_timeout = float(startup_timeout)
        self.logger = logger if logger is not None else get_ai_logger("mcp")
        self._client = MCPClient(
            name=name,
            is_stateful=True,
            mcp_config=StdioMCPConfig(
                command=command,
                args=list(args),
                env=dict(env or {}),
                cwd=cwd,
            ),
            execution_timeout=execution_timeout,
        )
        self._closed = False
        self._connect_task: asyncio.Task | None = None

    @property
    def client(self) -> MCPClient:
        return self._client

    @property
    def is_connected(self) -> bool:
        return bool(self._client.is_connected)

    def _check_open(self):
        if self._closed:
            raise RuntimeError("stdio MCP client is closed")

    async def connect(self):
        """Start the subprocess and fail fast when startup exceeds the timeout."""
        self._check_open()
        if self._connect_task is not None:
            raise RuntimeError("stdio MCP client is already connecting")
        self.logger.debug("Starting stdio MCP: name=%s command=%s", self.name, self._client.name)
        task = asyncio.create_task(
            self._client.connect(), name=f"polaris-stdio-mcp-connect-{self.name}",
        )
        self._connect_task = task
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=self.startup_timeout)
        except BaseException:
            # The native client spawns the subprocess inside connect(); the
            # handshake must finish or be cancelled before cleanup so the
            # child process is never left behind.
            task.cancel()
            await drain_task(task)
            await self._close_native()
            raise
        finally:
            self._connect_task = None

    async def _close_native(self):
        if not self._client.is_connected:
            return
        try:
            await await_completion(self._client.close())
        except Exception:
            pass

    def _ensure_connected(self):
        self._check_open()
        if not self._client.is_connected:
            raise RuntimeError("stdio MCP client is not connected; call connect() first")

    async def list_tools(self):
        self._ensure_connected()
        return await self._client.list_tools()

    async def list_raw_tools(self):
        self._ensure_connected()
        return await self._client.list_raw_tools()

    async def get_tool(self, name: str):
        self._ensure_connected()
        return await self._client.get_tool(name)

    async def close(self):
        """Terminate the subprocess; safe to call more than once."""
        if self._closed:
            return
        self._closed = True
        self.logger.debug("Closing stdio MCP: name=%s", self.name)
        task, self._connect_task = self._connect_task, None
        if task is not None and not task.done():
            task.cancel()
            await drain_task(task)
        await self._close_native()

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *_):
        await self.close()
