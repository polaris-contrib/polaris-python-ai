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

"""Expose Polaris-discovered MCP tools to native LangGraph graphs."""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import math
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext

try:
    import httpx2
    from jsonschema.exceptions import SchemaError
    from jsonschema.validators import validator_for
    from langchain_core.messages import ToolMessage
    from langchain_core.tools import BaseTool
    from langgraph.config import get_stream_writer
    from mcp import Client, StdioServerParameters
    from mcp.client.sse import sse_client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared.exceptions import MCPError
    from referencing import Registry
    from referencing.exceptions import Unresolvable
except ImportError as error:
    raise ImportError(
        "Install polaris-python-ai[langgraph,langgraph-mcp] to use Polaris MCP tools."
    ) from error

from polaris.pkg.model.error import SDKError, ServerCode
from polaris.pkg.model.service import InstanceType, RetStatus

from polaris_ai._async import await_completion, drain_task
from polaris_ai._mcp import (
    MCP_SSE,
    MCPClientPool,
    MCPResolver,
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
from polaris_ai.log import get_ai_logger
from polaris_ai.monitoring import (
    is_timeout_error,
    require_v2_monitoring_support,
    ret_code_for_status,
)

from .context import PolarisLangGraphContext

type ToolAuthorization = Callable[[str, dict], bool | Awaitable[bool]]


def _transport_error(error: BaseException) -> bool:
    if isinstance(error, BaseExceptionGroup):
        return any(_transport_error(item) for item in error.exceptions)
    return not isinstance(error, (PermissionError, RuntimeError)) and is_connection_error(error)


class _MCPConnection:
    """One replica's HTTP resources or persistent MCP session."""

    def __init__(
        self, name, *, transport=None, stateful=False, http_client=None,
        timeout=30.0, close_timeout=5.0, instance=None, disabled=(), reporter=None,
        limiter=None, logger=None, concurrent=False,
    ):
        self.name = name
        self.disable_tools = list(disabled)
        self._polaris_calls = 0
        self._polaris_retired = False
        self._polaris_instance_id = "" if instance is None else instance.get_id()
        self._instance = instance
        self._reporter = reporter
        self._limiter = limiter
        self._logger = logger
        self._new_client = transport
        self._stateful = stateful
        self._http_client = http_client
        self._timeout = timeout
        self._close_timeout = close_timeout
        self._serial = asyncio.Lock() if stateful and not concurrent else nullcontext()
        self._owner = None
        self._stop = asyncio.Event()
        self._connected = None
        self._closed = False

    async def connect(self):
        if self._closed:
            raise RuntimeError("MCP connection is closed")
        if self._stateful:
            ready = asyncio.get_running_loop().create_future()
            self._owner = asyncio.create_task(self._own_session(ready))
            async with asyncio.timeout(self._timeout):
                await ready

    async def _own_session(self, ready):
        try:
            async with self._new_client() as session:
                self._connected = session
                if not ready.done():
                    ready.set_result(None)
                await self._stop.wait()
        except Exception as error:
            if not ready.done():
                ready.set_exception(error)
            elif self._logger is not None and not self._stop.is_set():
                self._logger.warning_throttled(
                    ("session", self.name, self._polaris_instance_id),
                    "MCP session for %s ended: %s", self.name, error,
                )
        finally:
            self._connected = None
            if not ready.done():
                ready.cancel()

    @asynccontextmanager
    async def _session(self):
        if self._closed or self._polaris_retired:
            raise ConnectionError("MCP connection is unavailable")
        self._polaris_calls += 1
        try:
            if self._stateful:
                if self._connected is None:
                    raise ConnectionError("MCP session is no longer connected")
                yield self._connected
            else:
                async with AsyncExitStack() as stack:
                    async with asyncio.timeout(self._timeout):
                        session = await stack.enter_async_context(self._new_client())
                    yield session
        finally:
            self._polaris_calls -= 1
            if self._polaris_retired and not self._polaris_calls:
                await await_completion(self.close())

    @staticmethod
    async def _list(session):
        tools = []
        cursors = set()
        cursor = None
        while True:
            page = await session.list_tools(cursor=cursor)
            tools.extend(page.tools)
            cursor = page.next_cursor
            if cursor is None:
                return tools
            if cursor in cursors:
                raise ValueError("MCP returned a repeated tools/list cursor")
            cursors.add(cursor)

    async def list_all_raw_tools(self):
        async with asyncio.timeout(self._timeout), self._session() as session:
            return await self._list(session)

    async def call_tool(self, definition, arguments, progress_callback):
        try:
            async with self._serial, self._session() as session:
                if not self._stateful:
                    async with asyncio.timeout(self._timeout):
                        tools = await self._list(session)
                    available = tool_signature(tools)
                    expected = tool_signature([definition])
                    current = next((item for item in tools if item.name == definition.name), None)
                    if (available.get(definition.name) != expected[definition.name]
                            or current.annotations != definition.annotations):
                        raise ValueError(f"MCP tool definition changed for {definition.name!r}")
                if definition.name in (self.disable_tools or ()):
                    raise PermissionError(
                        f"MCP tool {definition.name!r} is disabled by its contract",
                    )
                return await self._send(session, definition.name, arguments, progress_callback)
        except ExceptionGroup as error:
            cause = error
            while isinstance(cause, ExceptionGroup) and len(cause.exceptions) == 1:
                cause = cause.exceptions[0]
            if cause is error:
                raise
            raise cause from error

    async def _send(self, session, name, arguments, progress_callback):
        observation = MCPCallObservation(name)
        started_at = time.monotonic()
        token = bind_mcp_observation(observation)
        status = RetStatus.RetFail
        try:
            async with asyncio.timeout(self._timeout):
                result = await session.session.call_tool(
                    name, arguments, read_timeout_seconds=self._timeout,
                    progress_callback=progress_callback,
                )
            if not result.is_error:
                status = RetStatus.RetSuccess
            return result
        except asyncio.CancelledError:
            status = RetStatus.RetUnknown
            raise
        except Exception as error:
            if is_timeout_error(error):
                status = RetStatus.RetTimeout
            if observation.http_status >= 400:
                self._polaris_retired = True
            raise
        finally:
            reset_mcp_observation(token)
            if self._reporter is not None:
                await self._report(observation, started_at, status)

    async def _report(self, observation, started_at, status):
        try:
            await self._reporter.report(
                service=self.name,
                called_instance=self._instance,
                host=self._instance.get_host(),
                port=self._instance.get_port(),
                method="tools/call",
                instance_type=InstanceType.MCP,
                started_at=started_at,
                started_ns=observation.started_ns,
                completed_at=time.time(),
                success=status == RetStatus.RetSuccess,
                timeout=status == RetStatus.RetTimeout,
                ret_status=status,
                ret_code=ret_code_for_status(status, observation.http_status),
                tool_name=self._limiter.normalize(observation.tool_name),
                http_status=observation.http_status,
            )
        except Exception as error:
            self._logger.warning_throttled(
                ("report", self.name), "Could not report MCP tool call for %s: %s",
                self.name, error,
            )

    async def close(self):
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        if self._owner is not None:
            try:
                await asyncio.wait_for(self._owner, self._close_timeout)
            except TimeoutError:
                pass
        if self._http_client is not None:
            await self._http_client.aclose()


def _observed_http_client(**options):
    return httpx2.AsyncClient(transport=ToolCallObservingTransport(), **options)


class _LangGraphMCPResolver(MCPResolver):
    def __init__(self, *args, close_timeout, concurrent, **kwargs):
        super().__init__(*args, **kwargs)
        self._close_timeout = close_timeout
        self._concurrent = concurrent

    async def async_client_for_instance(
        self, service, instance, *, scheme, headers, timeout, filter_contract,
        disabled_tools, reporter,
    ):
        url, _, protocol = mcp_endpoint(instance, scheme)
        http_client = None
        if protocol == MCP_SSE:
            def make_client():
                return Client(sse_client(
                    url, headers=headers, timeout=timeout,
                    httpx_client_factory=_observed_http_client,
                ))
        else:
            http_client = _observed_http_client(headers=headers, timeout=timeout)

            def make_client():
                return Client(streamable_http_client(url, http_client=http_client))

        connection = _MCPConnection(
            service, transport=make_client, stateful=protocol == MCP_SSE, http_client=http_client,
            timeout=timeout, close_timeout=self._close_timeout, instance=instance,
            disabled=disabled_tools, reporter=reporter, limiter=self._tool_label_limiter,
            logger=self.logger, concurrent=self._concurrent,
        )
        try:
            await connection.connect()
        except BaseException:
            await await_completion(connection.close())
            raise
        return connection


class _LangGraphMCPTool(BaseTool):
    """Preserve the MCP JSON arguments and the LangGraph tool-call identity."""

    args_schema: dict
    client: PolarisLangGraphMCPClient
    mcp_name: str

    def _run(self, *_args, **_kwargs):
        raise NotImplementedError("MCP tools require ainvoke or astream")

    async def ainvoke(self, input, config=None, **kwargs):
        if isinstance(input, dict) and input.get("type") == "tool_call" and "id" in input:
            call_id = input["id"]
            arguments = input["args"]
        else:
            call_id = None
            arguments = input
        progress = None
        if call_id is not None:
            try:
                writer = get_stream_writer()
            except RuntimeError:
                pass
            else:
                async def progress(current, total, message):
                    writer({
                        "tool_call_id": call_id, "tool": self.name,
                        "progress": current, "total": total, "message": message,
                    })
        try:
            result = await self.client.call_tool(
                self.mcp_name, arguments, progress_callback=progress,
            )
        except (LookupError, PermissionError, ValueError, SDKError) as error:
            if call_id is None:
                raise
            return ToolMessage(
                name=self.name, tool_call_id=call_id, content=str(error), status="error",
            )
        except (TimeoutError, MCPError, OSError, httpx2.HTTPError, RuntimeError,
                ExceptionGroup) as error:
            if call_id is None or (isinstance(error, ExceptionGroup) and not _transport_error(error)):
                raise
            return ToolMessage(
                name=self.name, tool_call_id=call_id, status="error",
                content=f"MCP tool {self.mcp_name!r} failed ({type(error).__name__})",
            )
        if call_id is None:
            return result
        content = "\n".join(item.text for item in result.content if item.type == "text")
        artifact = result.model_dump(mode="json", by_alias=True, exclude_none=True)
        if not content and result.structured_content is not None:
            content = json.dumps(result.structured_content, ensure_ascii=False)
        return ToolMessage(
            name=self.name, tool_call_id=call_id, content=content, artifact=artifact,
            status="error" if result.is_error else "success",
        )


class PolarisLangGraphMCPClient:
    """Expose one Polaris MCP service as async LangChain tools.

    The Polaris context is borrowed. Names in `allow_tools` explicitly authorize
    tools that the server has not declared read-only. Disabled contract entries
    take precedence over this list.
    """

    def __init__(
        self,
        polaris: PolarisLangGraphContext,
        service: str,
        *,
        alias: str = "",
        allow_tools: Sequence[str] = (),
        authorize_tool: ToolAuthorization | None = None,
        timeout: float = 30.0,
        close_timeout: float = 5.0,
        idle_timeout: float = 0.0,
        concurrent: bool = False,
        reporter=None,
        **resolver_options,
    ):
        polaris._check_open()
        self._initialize(service, alias, allow_tools, authorize_tool, timeout, close_timeout,
                         idle_timeout)
        get_config = getattr(polaris.context, "get_config", None)
        if callable(get_config):
            stat_reporter = get_config().get_global().get_stat_reporter()
            prometheus = stat_reporter.plugin.get("prometheus", {})
            version = (prometheus.get("reportVersion", 1) if isinstance(prometheus, dict)
                       else getattr(prometheus, "report_version", 1))
            if stat_reporter.enable and str(version) == "2":
                require_v2_monitoring_support()
        self._polaris = polaris
        resolver = _LangGraphMCPResolver(
            polaris.context, polaris.namespace, timeout=timeout, close_timeout=close_timeout,
            concurrent=concurrent, **resolver_options,
        )
        self._pool = MCPClientPool(resolver, self.name, reporter=reporter)
        self._service = self._pool.service_client()

    def _initialize(self, name, alias, allow_tools, authorize_tool, timeout, close_timeout,
                    idle_timeout):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("MCP service or stdio name is required")
        for value in (timeout, close_timeout, idle_timeout):
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError("MCP timeouts must be finite numbers")
        if timeout <= 0 or close_timeout <= 0 or idle_timeout < 0:
            raise ValueError("MCP timeouts must be positive and idle_timeout must be nonnegative")
        if isinstance(allow_tools, str):
            raise ValueError("allow_tools must be a sequence of MCP tool names")
        self.name = name.strip()
        self._alias = _client_name(alias or self.name)
        self._allowed = frozenset(allow_tools)
        self._authorize = authorize_tool
        self._timeout = timeout
        self._close_timeout = close_timeout
        self._idle_timeout = idle_timeout
        self._polaris = None
        self._pool = None
        self._service = None
        self._stdio = None
        self._stdio_tools = ()
        self._active = set()
        self._start_lock = asyncio.Lock()
        self._idle_task = None
        self._close_task = None
        self._started = False
        self._closed = False

    @classmethod
    def from_stdio(
        cls, name: str, command: str, args: Sequence[str] = (), *,
        env: dict[str, str] | None = None, cwd: str | None = None, alias: str = "",
        allow_tools: Sequence[str] = (), authorize_tool: ToolAuthorization | None = None,
        timeout: float = 30.0, close_timeout: float = 5.0,
        concurrent: bool = False,
    ):
        """Own a local stdio subprocess without creating a Polaris instance."""
        if not isinstance(command, str) or not command.strip() or isinstance(args, str):
            raise ValueError("stdio MCP requires a command and a sequence of arguments")
        self = cls.__new__(cls)
        self._initialize(name, alias, allow_tools, authorize_tool, timeout, close_timeout, 0.0)
        params = StdioServerParameters(command=command, args=list(args), env=env, cwd=cwd)
        self._stdio = _MCPConnection(
            self.name, transport=lambda: Client(params), stateful=True,
            timeout=timeout, close_timeout=close_timeout, logger=get_ai_logger("mcp"),
            concurrent=concurrent,
        )
        return self

    @property
    def selected_instance_id(self) -> str:
        return "" if self._service is None else self._service.selected_instance_id

    def _check_open(self):
        if self._closed:
            raise RuntimeError("Polaris LangGraph MCP client is closed")
        if self._polaris is not None:
            self._polaris._check_open()

    async def _wait_for_service(self):
        """Wait for a newly registered MCP service to become discoverable."""
        deadline = asyncio.get_running_loop().time() + self._timeout
        last_error = None
        while True:
            try:
                candidates = await self._pool.resolver.async_candidates(self.name)
            except SDKError as error:
                if error.server_code not in (
                    ServerCode.NotFoundResource, ServerCode.NotFoundService,
                ):
                    raise
                last_error = error
                candidates = []
            if candidates:
                return
            if asyncio.get_running_loop().time() >= deadline:
                if last_error is not None:
                    raise last_error
                raise LookupError(
                    f"MCP service did not appear: {self._polaris.namespace}/{self.name}",
                )
            await asyncio.sleep(0.2)

    async def _start(self):
        async with self._start_lock:
            self._check_open()
            if not self._started:
                if self._pool is not None:
                    await self._wait_for_service()
                    await self._pool.start()
                    if self._idle_timeout:
                        self._idle_task = asyncio.create_task(self._recycle_idle())
                else:
                    try:
                        await self._stdio.connect()
                        self._stdio_tools = tuple(await self._stdio.list_all_raw_tools())
                        tool_signature(self._stdio_tools)
                    except BaseException:
                        await await_completion(self._stdio.close())
                        raise
                self._started = True

    async def _operation(self, operation, *args):
        self._check_open()
        task = asyncio.create_task(operation(*args))
        self._active.add(task)
        try:
            return await task
        finally:
            self._active.discard(task)

    async def _recycle_idle(self):
        while not self._closed:
            await asyncio.sleep(self._idle_timeout)
            await self._service.recycle_idle(self._idle_timeout)

    async def _list_raw_tools(self):
        await self._start()
        if self._service is None:
            return self._stdio_tools
        return tuple(await self._service.list_tools())

    async def list_raw_tools(self):
        """Return copies of the currently visible tools."""
        return copy.deepcopy(await self._operation(self._list_raw_tools))

    async def list_tools(self) -> list[BaseTool]:
        tools = []
        names = set()
        for definition in await self.list_raw_tools():
            normalized = re.sub(r"[^a-zA-Z0-9_-]", "x", definition.name)
            name = f"mcp__{self._alias}__{normalized}"
            if name in names:
                raise ValueError(f"MCP tool name collision for {name!r}")
            names.add(name)
            tools.append(_LangGraphMCPTool(
                name=name, description=definition.description or definition.name,
                args_schema=definition.input_schema, client=self, mcp_name=definition.name,
            ))
        return tools

    async def _call_tool(self, name, arguments, progress_callback):
        await self._start()
        service = self._service
        if service is None:
            connection = self._stdio
            definitions = {tool.name: tool for tool in self._stdio_tools}
        else:
            service._active_calls += 1
            try:
                connection = await service._ensure()
            except BaseException:
                service._active_calls -= 1
                raise
            definitions = service._tools
        try:
            definition = definitions.get(name)
            if definition is None:
                raise LookupError(f"MCP tool {name!r} is unavailable on {self.name!r}")
            if not isinstance(arguments, dict):
                raise ValueError("MCP tool arguments must be a JSON object")
            schema = definition.input_schema
            validator_type = validator_for(schema)
            try:
                validator_type.check_schema(schema)
                validator = validator_type(schema, registry=Registry())
                valid = validator.is_valid(arguments)
            except (SchemaError, Unresolvable) as error:
                raise ValueError(f"Invalid input schema for MCP tool {name!r}") from error
            if not valid:
                raise ValueError(f"Arguments for MCP tool {name!r} do not match its schema")
            if self._authorize is None:
                authorized = name in self._allowed or bool(
                    definition.annotations and definition.annotations.read_only_hint,
                )
            else:
                authorized = self._authorize(name, copy.deepcopy(arguments))
                if inspect.isawaitable(authorized):
                    authorized = await authorized
                if service is not None:
                    connection = await service._ensure()
                    if name not in service._tools:
                        authorized = False
                    else:
                        definition = service._tools[name]
            if authorized is not True:
                raise PermissionError(f"MCP tool {name!r} requires application authorization")
            try:
                return await connection.call_tool(definition, arguments, progress_callback)
            except Exception as error:
                if service is not None:
                    if connection._polaris_retired:
                        await self._pool.invalidate_client(connection)
                    elif _transport_error(error):
                        await service._handle_tool_failure(connection, error)
                raise
        finally:
            if service is not None:
                service._active_calls -= 1
                service._last_access = time.monotonic()

    async def call_tool(self, name: str, arguments: dict, *, progress_callback=None):
        """Call a visible and authorized raw MCP tool once."""
        return await self._operation(self._call_tool, name, arguments, progress_callback)

    async def _refresh(self):
        await self._start()
        if self._pool is not None:
            await self._pool.refresh()

    async def refresh(self):
        await self._operation(self._refresh)

    async def _close(self):
        if self._idle_task is not None:
            self._idle_task.cancel()
            await asyncio.gather(self._idle_task, return_exceptions=True)
        if self._active:
            _, pending = await asyncio.wait(tuple(self._active), timeout=self._close_timeout)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        async with self._start_lock:
            if self._pool is not None:
                await self._pool.close()
            elif self._stdio is not None:
                await self._stdio.close()

    async def async_close(self):
        if self._close_task is None:
            self._closed = True
            self._close_task = asyncio.create_task(self._close())
        try:
            await asyncio.shield(self._close_task)
        except asyncio.CancelledError:
            await drain_task(self._close_task)
            raise

    async def __aenter__(self):
        try:
            await self._operation(self._start)
        except BaseException:
            await self.async_close()
            raise
        return self

    async def __aexit__(self, *_):
        await self.async_close()
