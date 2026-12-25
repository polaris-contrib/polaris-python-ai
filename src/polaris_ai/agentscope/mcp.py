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
    from httpx2 import TransportError
    from mcp.client.sse import sse_client
    from mcp.client.streamable_http import streamable_http_client
except ImportError as error:
    raise ImportError(
        "Polaris MCP support requires pip install 'polaris-python-ai[mcp]'."
    ) from error

from polaris.api.consumer import ConsumerAPI
from polaris.pkg.model.contract import (
    GetServiceContractRequest,
    ServiceFeatureStatus,
    ServiceFeatureType,
)
from polaris.pkg.model.service import (
    GetHealthyInstancesRequest,
    GetInstancesRequest,
    InstanceType,
    RetStatus,
)

from polaris_ai._async import await_completion, drain_task
from polaris_ai.agentscope._mcp_compat import (
    DEFAULT_SSE_READ_TIMEOUT,
    DEFAULT_TIMEOUT,
    create_http_client,
    install_observing_transport,
)
from polaris_ai.agentscope.mcp_observation import (
    MCPCallObservation,
    ToolCallObservingTransport,
    bind_mcp_observation,
    reset_mcp_observation,
)
from polaris_ai.log import get_ai_logger
from polaris_ai.metrics import PolarisCallReporter, close_reporter, get_ai_metrics
from polaris_ai.monitoring import (
    ToolLabelLimiter,
    is_timeout_error,
    ret_code_for_status,
)

MCP_DEFAULT_TIMEOUT = DEFAULT_TIMEOUT
MCP_DEFAULT_SSE_READ_TIMEOUT = DEFAULT_SSE_READ_TIMEOUT
_compat_logger = get_ai_logger("mcp")

MCP_STREAMABLE_HTTP = "mcp-streamable-http"
MCP_SSE = "mcp-sse"
MCP_PROTOCOLS = (MCP_STREAMABLE_HTTP, MCP_SSE)
MCP_SERVER_NAME = "mcp-server-name"
MCP_PROTOCOL_VERSION = "mcp-protocol-version"
MCP_ENDPOINT_PATH = "mcp-endpoint-path"
MCP_SCHEME = "mcp-scheme"
MCPPoolKey = tuple[str, str, str, str, str]


def _client_name(service: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_-]", "-", service.strip())
    return name or "polaris-mcp"


def _versions(value: str) -> set[str]:
    return {item.strip() for item in value.split(",") if item.strip()}


def is_connection_error(error: BaseException) -> bool:
    """Whether a Tool call failed because the MCP session or transport broke."""
    if isinstance(error, BaseExceptionGroup):
        return any(is_connection_error(item) for item in error.exceptions)
    if isinstance(error, (OSError, TimeoutError, RuntimeError, TransportError)):
        return True
    try:
        from mcp.shared.exceptions import MCPError
    except ImportError:
        return False
    if not isinstance(error, MCPError):
        return False
    try:
        from mcp_types import CONNECTION_CLOSED
    except ImportError:
        CONNECTION_CLOSED = -32000
    return error.code == CONNECTION_CLOSED


def _is_timeout(error: BaseException) -> bool:
    return is_timeout_error(error)


def mcp_endpoint(instance, scheme: str = "") -> tuple[str, int, str]:
    """Build the AgentScope MCP URL, port and native protocol for an instance."""
    protocol = instance.get_protocol()
    if protocol not in MCP_PROTOCOLS:
        raise ValueError(f"Unsupported MCP protocol {protocol!r}")
    selected_scheme = scheme or instance.get_metadata().get(MCP_SCHEME, "http")
    if selected_scheme not in ("http", "https"):
        raise ValueError("MCP scheme must be http or https")
    path = instance.get_metadata().get(MCP_ENDPOINT_PATH) or (
        "/sse" if protocol == MCP_SSE else "/mcp"
    )
    if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
        raise ValueError("MCP endpoint path must be an absolute path without query or fragment")
    host = instance.get_host()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{selected_scheme}://{host}:{instance.get_port()}{path}", instance.get_port(), protocol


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
                        timeout=_is_timeout(error),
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
                    timeout=_is_timeout(error),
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


class PolarisMCPResolver:
    """Resolve MCP instances and compose native AgentScope MCP clients."""

    def __init__(
        self,
        sdk_context,
        namespace: str = "default",
        *,
        client_factory=PolarisMCPClient,
        caller_service: str = "",
        labels: str = "",
        protocol_version: str = "",
        scheme: str = "",
        timeout: float = 30.0,
        filter_contract: bool = True,
        headers: dict[str, str] | None = None,
        reporter_close_timeout: float = 1.0,
        logger=None,
        metrics_logger=None,
    ):
        if sdk_context is None or sdk_context.is_destroy():
            raise ValueError("An active SDKContext is required")
        self.namespace = namespace.strip() or "default"
        self.consumer = ConsumerAPI(sdk_context)
        self.client_factory = client_factory
        self.caller_service = caller_service
        self.labels = labels
        self.protocol_version = protocol_version
        self.scheme = scheme
        self.timeout = timeout
        self.filter_contract = filter_contract
        self.headers = dict(headers or {})
        self.reporter_close_timeout = max(0.0, float(reporter_close_timeout))
        self.logger = logger if logger is not None else get_ai_logger("mcp")
        self.metrics_logger = (
            metrics_logger if metrics_logger is not None else get_ai_logger("metrics")
        )
        self._tool_label_limiter = ToolLabelLimiter()

    def create_reporter(self) -> PolarisCallReporter:
        """Create one reporter configured for this resolver's call identity."""
        return PolarisCallReporter(
            self.consumer,
            self.namespace,
            caller_service=self.caller_service,
            labels=self.labels,
            logger=self.metrics_logger,
        )

    async def async_candidates(self, service: str, *, protocol_version: str | None = None):
        if not isinstance(service, str) or not service.strip():
            raise ValueError("MCP service is required")
        self.logger.debug(
            "Discovering MCP candidates: namespace=%s service=%s protocolVersion=%s",
            self.namespace, service,
            self.protocol_version if protocol_version is None else protocol_version,
        )
        response = await self.consumer.async_get_healthy_instances(
            GetHealthyInstancesRequest(
                namespace=self.namespace,
                service=service.strip(),
                exclude_offline_service=True,
            )
        )
        result = []
        requested = _versions(
            self.protocol_version if protocol_version is None else protocol_version
        )
        for instance in [] if response is None else response.get_instances():
            if not instance.is_healthy() or instance.is_isolated():
                continue
            if instance.get_protocol() not in MCP_PROTOCOLS:
                continue
            versions = _versions(instance.get_metadata().get(MCP_PROTOCOL_VERSION, ""))
            if requested and versions and not requested.intersection(versions):
                continue
            result.append(instance)
        self.logger.debug(
            "Discovered MCP candidates: service=%s healthy=%d",
            service, len(result),
        )
        return result

    async def async_disabled_tools(
        self, service: str, *, protocol: str = "", version: str = "",
        previous: Sequence[str] = (),
    ) -> list[str]:
        try:
            contract = await self.consumer.async_get_service_contract(
                GetServiceContractRequest(
                    namespace=self.namespace,
                    service=service,
                    protocol=protocol,
                    version=version,
                )
            )
            disabled = [] if contract is None else [
                feature.name
                for feature in contract.service_features
                if feature.type == ServiceFeatureType.MCP_TOOL
                and feature.status == ServiceFeatureStatus.DISABLED
            ]
        except Exception as error:
            self.logger.warning_throttled(
                ("contract", service),
                "MCP contract unavailable for %s; keeping the last known Tool filter: %s",
                service,
                error,
            )
            return list(previous)
        self.logger.debug(
            "Loaded MCP contract filter: service=%s protocol=%s version=%s disabledTools=%d",
            service, protocol, version, len(disabled),
        )
        return disabled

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


class IncompatibleMCPToolsError(RuntimeError):
    """A candidate replica does not match the Toolkit's published Tool contract."""


def _freeze(value):
    """Return a hashable canonical form where object key order does not matter."""
    if isinstance(value, dict):
        return ("dict", tuple(sorted(
            (str(key), _freeze(item)) for key, item in value.items()
        )))
    if isinstance(value, (list, tuple)):
        return ("list", tuple(_freeze(item) for item in value))
    return (type(value).__name__, repr(value))


def tool_signature(tools) -> dict[str, tuple]:
    """Build the comparable contract of one MCP replica's Tool definitions."""
    result = {}
    for tool in tools:
        if tool.name in result:
            raise IncompatibleMCPToolsError(f"Duplicate MCP tool name {tool.name!r}")
        result[tool.name] = (
            tool.description or "",
            _freeze(tool.input_schema),
            _freeze(tool.output_schema),
        )
    return result


def published_tools(client, tools) -> list:
    """Return the Tool definitions this replica may expose to the Toolkit."""
    disabled = set(getattr(client, "disable_tools", None) or ())
    enabled = getattr(client, "enable_tools", None)
    return [
        tool for tool in tools
        if tool.name not in disabled and (enabled is None or tool.name in enabled)
    ]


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


class PolarisMCPToolkitClient:
    """Stable logical MCP client retained by an AgentScope Toolkit.

    The Toolkit binds this object once. It selects one initialized replica from
    a :class:`PolarisMCPClientPool`, compares the replica's Tool definitions
    with the contract published to the Toolkit, and keeps the same Tool
    objects while the underlying connection is replaced. In-flight calls keep
    their original connection through the pool's reference counting.
    """

    def __init__(self, pool: "PolarisMCPClientPool", *, owned: bool = False, logger=None):
        self._pool = pool
        self._owned = owned
        self._service = pool.service
        self._name = _client_name(pool.service)
        self.logger = logger if logger is not None else pool.resolver.logger
        self.metrics = get_ai_metrics()
        self._current = None
        self._last_instance_id = ""
        self._contract: dict[str, tuple] | None = None
        self._raw_tools = ()
        self._tools: dict[str, _StableMCPTool] = {}
        self._lock = asyncio.Lock()
        self._closed = False
        self._references = 1
        self._active_calls = 0
        self._last_access = time.monotonic()

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_stateful(self) -> bool:
        # The logical client does not own one physical connection.
        return False

    @property
    def service(self) -> str:
        return self._service

    @property
    def selected_instance_id(self) -> str:
        client = self._current
        return "" if client is None else client._polaris_instance_id

    @property
    def tools(self) -> tuple[_StableMCPTool, ...]:
        return tuple(self._tools.values())

    def _check_open(self):
        if self._closed or self._pool._closed:
            raise RuntimeError("MCP toolkit client is closed")

    def _check_tool_enabled(self, client, name: str):
        if name in (getattr(client, "disable_tools", None) or ()):
            # The Toolkit may still hold a Tool object published before the
            # contract disabled it; never forward that call to the server.
            raise ValueError(
                f"MCP tool {name!r} is disabled by the service contract "
                f"for {self._service}"
            )
        if name not in self._tools:
            raise ValueError(f"Tool {name!r} not found in MCP server {self._name!r}")

    def retain(self) -> "PolarisMCPToolkitClient":
        """Add one Toolkit reference; the pool closes after the last release."""
        self._check_open()
        self._references += 1
        return self

    async def _select(self, *, refresh_missing=True):
        candidates = list(self._pool.clients)
        if not candidates and refresh_missing:
            # Access holds the Toolkit lock; do not notify Toolkit clients.
            await self._pool._refresh(notify=False)
            candidates = list(self._pool.clients)
        if self._current is not None and self._current in candidates:
            return self._current
        self._current = None
        errors = []
        for client in candidates:
            try:
                tools = await client.list_all_raw_tools()
                contract = tool_signature(tools)
                if self._contract is not None and contract != self._contract:
                    raise IncompatibleMCPToolsError(
                        f"MCP replica {client._polaris_instance_id!r} tool "
                        "definitions changed"
                    )
                self._check_open()
                if client not in self._pool.clients:
                    continue
                previous_id = self._last_instance_id
                self._current = client
                self._last_instance_id = client._polaris_instance_id
                if self._contract is None:
                    self._contract = contract
                self._raw_tools = tuple(tools)
                self._rebuild_tools(published_tools(client, self._raw_tools))
                if not previous_id:
                    self.logger.debug(
                        "Selected MCP replica: service=%s instance=%s tools=%d",
                        self._service, client._polaris_instance_id, len(tools),
                    )
                elif previous_id != self._last_instance_id:
                    self.metrics.inc(
                        "mcp_replica_switch_total",
                        service=self._service,
                    )
                    self.logger.info(
                        "Switched MCP replica: service=%s from=%s to=%s tools=%d",
                        self._service, previous_id,
                        client._polaris_instance_id, len(tools),
                    )
                return client
            except Exception as error:
                errors.append(error)
                # The pool owns this connection and may share it with other
                # Toolkit clients, so an incompatible replica is skipped rather
                # than closed here. The current connection stays untouched.
                self.metrics.inc(
                    "mcp_replica_rejected_total",
                    service=self._service,
                    reason=type(error).__name__,
                )
                self.logger.warning_throttled(
                    ("replica", self._service, client._polaris_instance_id),
                    "Skipping MCP replica %s for %s: %s",
                    client._polaris_instance_id, self._service, error,
                )
        if errors:
            raise errors[-1]
        raise LookupError(f"No MCP client is available for {self._service}")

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

    async def _ensure(self):
        async with self._lock:
            while True:
                self._check_open()
                self._last_access = time.monotonic()
                client = await self._select()
                # Contract updates do not emit an instance watch event.
                if await self._pool.refresh_contract(client):
                    self._check_open()
                    self._rebuild_tools(published_tools(client, self._raw_tools))
                    return client

    async def list_tools(self) -> list[_StableMCPTool]:
        client = await self._ensure()
        self.logger.debug(
            "Listing MCP tools: service=%s instance=%s tools=%d",
            self._service, client._polaris_instance_id, len(self._tools),
        )
        return list(self._tools.values())

    async def list_raw_tools(self):
        client = await self._ensure()
        return await client.list_raw_tools()

    async def get_tool(self, name: str) -> _StableMCPTool:
        await self._ensure()
        tool = self._tools.get(name)
        if tool is None:
            raise ValueError(f"Tool {name!r} not found in MCP server {self._name!r}")
        return tool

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

    async def _handle_tool_failure(self, client, error):
        if is_connection_error(error):
            # Retire the failed replica for future calls; never replay this one.
            await self._pool.invalidate_client(client)
            if self._current is client:
                self._current = None

    async def check_tool_permissions(self, name: str):
        client = await self._ensure()
        self._check_tool_enabled(client, name)
        tool = await client.get_tool(name)
        return await tool.check_permissions()

    async def refresh(self):
        """Revalidate the selected replica after a pool reconcile."""
        if self._closed:
            return
        async with self._lock:
            if self._closed:
                return
            try:
                client = await self._select(refresh_missing=False)
                self._rebuild_tools(published_tools(client, self._raw_tools))
            except Exception as error:
                self.logger.warning_throttled(
                    ("refresh", self._service),
                    "No compatible MCP replica after refresh for %s: %s",
                    self._service, error,
                )

    async def recycle_idle(self, timeout: float) -> bool:
        """Release idle physical connections while keeping the logical client."""
        if timeout <= 0 or self._lock.locked():
            return False
        async with self._lock:
            if (self._closed or self._active_calls > 0
                    or time.monotonic() - self._last_access < timeout):
                return False
            return await self._pool.release_all_for_idle(self)

    async def close(self):
        """Release one reference; close the pool after the last reference."""
        if self._closed:
            return
        self._references -= 1
        if self._references > 0:
            return
        self._closed = True
        self._pool._unregister_toolkit_client(self)
        self._current = None
        self._tools.clear()
        if self._owned:
            await self._pool.close()

    async def _close_owned_pool(self):
        """Shut down a Runtime-owned client regardless of Toolkit references."""
        await self._pool.close()

    async def release(self):
        await self.close()

    async def __aenter__(self):
        self._check_open()
        await self._ensure()
        return self

    async def __aexit__(self, *_):
        await self.close()


class PolarisMCPClientPool:
    """Maintain one MCP client per watched healthy Polaris instance."""

    def __init__(self, resolver: PolarisMCPResolver, service: str, **client_options):
        self.resolver = resolver
        self.service = service
        options = {
            "scheme": resolver.scheme,
            "headers": resolver.headers,
            "timeout": resolver.timeout,
            "filter_contract": resolver.filter_contract,
            **client_options,
        }
        configured_protocol = options.pop("protocol_version", resolver.protocol_version)
        self.protocol_version = (
            resolver.protocol_version if configured_protocol is None else configured_protocol
        )
        self.client_options = options
        provided_reporter = self.client_options.pop("reporter", None)
        if provided_reporter is None:
            self._reporter = resolver.create_reporter()
            self._owns_reporter = True
        else:
            self._reporter = provided_reporter
            self._owns_reporter = False
        self._reporter_closed = False
        self._clients: dict[MCPPoolKey, MCPClient] = {}
        self._contract_filters: dict[tuple[str, str], tuple[str, ...]] = {}
        self._watch = None
        self._watch_token = None
        self._refresh_event = asyncio.Event()
        self._task = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._cursor = 0
        self._toolkit_clients: list[PolarisMCPToolkitClient] = []
        self._idle = False

    @property
    def clients(self):
        return tuple(self._clients.values())

    def toolkit_client(self, *, owned: bool = False, logger=None) -> PolarisMCPToolkitClient:
        """Return a stable logical client that follows this pool's replicas."""
        if self._closed:
            raise RuntimeError("MCP client pool is closed")
        client = PolarisMCPToolkitClient(self, owned=owned, logger=logger)
        self._toolkit_clients.append(client)
        return client

    def _unregister_toolkit_client(self, client: PolarisMCPToolkitClient):
        if client in self._toolkit_clients:
            self._toolkit_clients.remove(client)

    async def _notify_toolkit_clients(self):
        for client in tuple(self._toolkit_clients):
            try:
                await client.refresh()
            except Exception as error:
                self.resolver.logger.warning_throttled(
                    ("toolkit-refresh", self.service),
                    "Failed to refresh MCP toolkit client for %s: %s",
                    self.service, error,
                )

    async def retire(self, client):
        """Retire a client that is no longer selected, waiting for in-flight calls."""
        client._polaris_retired = True
        if getattr(client, "_polaris_calls", 0) <= 0:
            await self._close_clients((client,))

    async def release_all_for_idle(self, client: PolarisMCPToolkitClient) -> bool:
        """Drop every physical connection for a sole idle toolkit client."""
        return await await_completion(self._release_all_for_idle(client))

    async def _release_all_for_idle(self, client: PolarisMCPToolkitClient) -> bool:
        async with self._lock:
            if (self._closed or self._idle or self._toolkit_clients != [client]
                    or client._active_calls > 0
                    or any(getattr(item, "_polaris_calls", 0) > 0 for item in self.clients)):
                return False
            await self._stop_watch()
            self._idle = True
            clients = tuple(self._clients.values())
            self._clients.clear()
            client._current = None
        await self._close_clients(clients)
        self.resolver.logger.debug(
            "Recycled idle MCP connections: service=%s clients=%d",
            self.service, len(clients),
        )
        return True

    async def invalidate_client(self, client):
        """Remove one failed replica and retire it after in-flight calls."""
        async with self._lock:
            for key, value in list(self._clients.items()):
                if value is client:
                    del self._clients[key]
        await self.retire(client)

    async def start(self):
        """Load clients once and subscribe to service cache lifecycle events."""
        if self._closed:
            raise RuntimeError("MCP client pool is closed")
        if self._task is not None:
            return self
        try:
            async with self._lock:
                await self._start_watch()
            await self.refresh()
            self._task = asyncio.create_task(self._run(), name=f"polaris-mcp-pool-{self.service}")
            self.resolver.logger.info(
                "Started MCP client pool: service=%s clients=%d",
                self.service, len(self._clients),
            )
        except BaseException:
            try:
                await await_completion(self._cleanup_start_failure())
            except asyncio.CancelledError:
                pass
            raise
        return self

    async def _start_watch(self):
        loop = asyncio.get_running_loop()
        token = object()

        def schedule():
            if self._watch_token is token:
                self._refresh_event.set()

        def changed(_event):
            loop.call_soon_threadsafe(schedule)

        self._watch = await self.resolver.consumer.async_watch_service(
            GetInstancesRequest(
                namespace=self.resolver.namespace,
                service=self.service,
                exclude_offline_service=True,
            ),
            changed,
        )
        self._watch_token = token

    async def _stop_watch(self):
        if self._watch is not None:
            await self.resolver.consumer.async_unwatch_service(self._watch)
            self._watch = None
        self._watch_token = None
        self._refresh_event.clear()

    async def _cleanup_start_failure(self):
        self._closed = True
        clients, self._clients = tuple(self._clients.values()), {}
        try:
            await self._close_clients(clients)
        finally:
            try:
                await self._stop_watch()
            finally:
                await self._close_reporter()

    async def _run(self):
        while not self._closed:
            await self._refresh_event.wait()
            if self._closed:
                return
            self._refresh_event.clear()
            token = self._watch_token
            if token is None:
                continue
            try:
                await self._refresh(watch_token=token)
            except Exception as error:
                self.resolver.logger.warning_throttled(
                    ("pool-refresh", self.service),
                    "Failed to refresh MCP pool for %s: %s", self.service, error,
                )

    async def refresh(self):
        """Reconcile current healthy instances with the native client pool."""
        await self._refresh()

    async def _read_contract(self, key: tuple[str, str]) -> tuple[str, ...]:
        if not self.client_options["filter_contract"]:
            return ()
        protocol, version = key
        disabled = await self.resolver.async_disabled_tools(
            self.service, protocol=protocol, version=version,
            previous=self._contract_filters.get(key, ()),
        )
        return tuple(sorted(set(disabled)))

    async def refresh_contract(self, client) -> bool:
        """Refresh this replica's policy while keeping its physical connection."""
        async with self._lock:
            key = next((key for key, item in self._clients.items() if item is client), None)
            if self._closed or key is None:
                return False
            if self.client_options["filter_contract"]:
                contract_key = key[1:3]
                disabled = await self._read_contract(contract_key)
                if self._closed:
                    return False
                self._remember_contract(contract_key, disabled)
                for replica_key, replica in self._clients.items():
                    if replica_key[1:3] == contract_key:
                        replica.disable_tools = list(disabled) or None
            return True

    def _remember_contract(self, key, disabled):
        if disabled:
            self._contract_filters[key] = disabled
        else:
            self._contract_filters.pop(key, None)

    async def _refresh(self, *, watch_token=None, notify=True):
        errors: list[tuple[str, Exception]] = []
        async with self._lock:
            if self._closed:
                return
            if watch_token is not None and (self._idle or watch_token is not self._watch_token):
                return
            # An explicit refresh resumes discovery after an idle recycle.
            if self._idle:
                await self._start_watch()
                self._idle = False
            self.resolver.logger.debug(
                "Refreshing MCP client pool: service=%s currentClients=%d",
                self.service, len(self._clients),
            )
            instances = await self.resolver.async_candidates(
                self.service,
                protocol_version=self.protocol_version,
            )
            desired: dict[MCPPoolKey, object] = {}
            filters: dict[tuple[str, str], tuple[str, ...]] = {}
            for instance in instances:
                try:
                    url, _port, protocol = mcp_endpoint(
                        instance, self.client_options.get("scheme", "")
                    )
                except ValueError as error:
                    self.resolver.logger.warning_throttled(
                        ("invalid-instance", self.service, instance.get_id()),
                        "Skipping invalid MCP instance %s: %s", instance.get_id(), error,
                    )
                    continue
                contract_key = (protocol, instance.get_version())
                if contract_key not in filters:
                    filters[contract_key] = await self._read_contract(contract_key)
                key: MCPPoolKey = (
                    url,
                    *contract_key,
                    instance.get_metadata().get(MCP_PROTOCOL_VERSION, ""),
                    instance.get_id(),
                )
                desired[key] = instance

            next_clients: dict[MCPPoolKey, MCPClient] = {}
            created = []
            try:
                for key, instance in desired.items():
                    client = self._clients.get(key)
                    if client is None:
                        try:
                            client = await self.resolver.async_client_for_instance(
                                self.service,
                                instance,
                                disabled_tools=list(filters[key[1:3]]),
                                reporter=self._reporter,
                                **self.client_options,
                            )
                        except Exception as error:
                            # One unreachable replica must not block the
                            # others; the next watch refresh retries it.
                            errors.append((instance.get_id(), error))
                            get_ai_metrics().inc(
                                "mcp_replica_connect_failure_total",
                                service=self.service,
                                reason=type(error).__name__,
                            )
                            self.resolver.logger.warning_throttled(
                                ("connect", self.service, instance.get_id()),
                                "Skipping unreachable MCP instance %s for %s: %s",
                                instance.get_id(), self.service, error,
                            )
                            continue
                        created.append(client)
                    next_clients[key] = client
            except BaseException:
                try:
                    await self._close_clients(created)
                except asyncio.CancelledError:
                    pass
                raise

            if self._closed:
                await self._close_clients(created)
                self.resolver.logger.debug(
                    "Discarded MCP clients created during close: service=%s count=%d",
                    self.service, len(created),
                )
                return

            previous_keys = set(self._clients)
            next_keys = set(next_clients)
            if self.client_options["filter_contract"]:
                for key, client in next_clients.items():
                    client.disable_tools = list(filters[key[1:3]]) or None
                for key, disabled in filters.items():
                    self._remember_contract(key, disabled)
            previous, self._clients = self._clients, next_clients
            await self._close_clients(
                tuple(client for key, client in previous.items() if key not in next_clients)
            )
            self.resolver.logger.debug(
                "MCP client pool reconciled: service=%s added=%s removed=%s",
                self.service, sorted(next_keys - previous_keys), sorted(previous_keys - next_keys),
            )
            if next_keys != previous_keys:
                self.resolver.logger.info(
                    "MCP client pool changed: service=%s before=%d after=%d added=%d removed=%d",
                    self.service, len(previous_keys), len(next_keys),
                    len(next_keys - previous_keys), len(previous_keys - next_keys),
                )
        # Toolkit refreshes take the Toolkit lock and may call back into this
        # pool, so they must run after the pool lock is released.
        if notify:
            await self._notify_toolkit_clients()
        if desired and not next_clients and errors:
            raise errors[-1][1]

    async def _close_clients(self, clients):
        async def close_all():
            for client in clients:
                if getattr(client, "_polaris_calls", 0) > 0:
                    client._polaris_retired = True
                    continue
                try:
                    await client.close()
                except Exception as error:
                    self.resolver.logger.warning_throttled(
                        ("close-client", self.service, getattr(client, "name", "")),
                        "Failed to close MCP client for %s: %s", self.service, error,
                    )

        await await_completion(close_all())

    async def _close_resources(self, task):
        if task is not None:
            await task
        async with self._lock:
            try:
                await self._stop_watch()
            finally:
                clients, self._clients = tuple(self._clients.values()), {}
                self._contract_filters.clear()
                await self._close_clients(clients)

    def choose_client(self):
        """Return the next connected client using round-robin selection."""
        clients = list(self._clients.values())
        if not clients:
            raise LookupError(f"No MCP client is available for {self.service}")
        self._cursor %= len(clients)
        client = clients[self._cursor]
        self._cursor = (self._cursor + 1) % len(clients)
        return client

    async def close(self):
        """Stop watch updates and close all owned MCP clients."""
        self._closed = True
        self._refresh_event.set()
        task, self._task = self._task, None
        for client in tuple(self._toolkit_clients):
            client._closed = True
            client._current = None
            client._tools.clear()
        self._toolkit_clients.clear()
        self.resolver.logger.debug(
            "Closing MCP client pool: service=%s clients=%d",
            self.service, len(self._clients),
        )
        try:
            await await_completion(self._close_resources(task))
        finally:
            await self._close_reporter()
        self.resolver.logger.info("Closed MCP client pool: service=%s", self.service)

    async def _close_reporter(self):
        if self._reporter_closed:
            return
        if not self._owns_reporter:
            self._reporter_closed = True
            return
        try:
            self._reporter_closed = await close_reporter(
                self._reporter, self.resolver.reporter_close_timeout,
            )
        except Exception as error:
            self.resolver.logger.warning_throttled(
                ("close-reporter", self.service),
                "Failed to close MCP pool reporter: service=%s error=%r",
                self.service, error,
            )

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *_):
        await self.close()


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
