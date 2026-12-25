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

"""Framework-independent Polaris MCP discovery and replica lifecycle."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Sequence

from httpx2 import TransportError
from polaris.api.consumer import ConsumerAPI
from polaris.pkg.model.contract import (
    GetServiceContractRequest,
    ServiceFeatureStatus,
    ServiceFeatureType,
)
from polaris.pkg.model.service import GetHealthyInstancesRequest, GetInstancesRequest

from polaris_ai._async import await_completion
from polaris_ai.log import get_ai_logger
from polaris_ai.metrics import PolarisCallReporter, close_reporter, get_ai_metrics
from polaris_ai.monitoring import ToolLabelLimiter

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


def mcp_endpoint(instance, scheme: str = "") -> tuple[str, int, str]:
    """Build the MCP URL, port and native protocol for an instance."""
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


def disabled_contract_tools(contract) -> list[str]:
    if contract is None:
        return []
    return [
        feature.name
        for feature in contract.service_features
        if feature.type == ServiceFeatureType.MCP_TOOL
        and feature.status == ServiceFeatureStatus.DISABLED
    ]


class MCPResolver:
    """Discover Polaris MCP instances and read their contract policy."""

    def __init__(
        self,
        sdk_context,
        namespace: str = "default",
        *,
        caller_service: str = "",
        labels: str = "",
        protocol_version: str = "",
        scheme: str = "",
        timeout: float = 30.0,
        filter_contract: bool = True,
        contract_type: str = "",
        headers: dict[str, str] | None = None,
        reporter_close_timeout: float = 1.0,
        logger=None,
        metrics_logger=None,
    ):
        if sdk_context is None or sdk_context.is_destroy():
            raise ValueError("An active SDKContext is required")
        self.namespace = namespace.strip() or "default"
        self.consumer = self._create_consumer(sdk_context)
        self.caller_service = caller_service
        self.labels = labels
        self.protocol_version = protocol_version
        self.scheme = scheme
        self.timeout = timeout
        self.filter_contract = filter_contract
        self.contract_type = contract_type.strip()
        self.headers = dict(headers or {})
        self.reporter_close_timeout = max(0.0, float(reporter_close_timeout))
        self.logger = logger if logger is not None else get_ai_logger("mcp")
        self.metrics_logger = (
            metrics_logger if metrics_logger is not None else get_ai_logger("metrics")
        )
        self._tool_label_limiter = ToolLabelLimiter()

    def _create_consumer(self, sdk_context):
        return ConsumerAPI(sdk_context)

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

    async def async_get_contract(self, service: str, *, protocol: str, version: str):
        return await self.consumer.async_get_service_contract(
            GetServiceContractRequest(
                namespace=self.namespace,
                service=service,
                protocol=protocol,
                version=version,
                **({"type": self.contract_type} if self.contract_type else {}),
            )
        )

    async def async_disabled_tools(
        self, service: str, *, protocol: str = "", version: str = "",
        previous: Sequence[str] = (),
    ) -> list[str]:
        try:
            contract = await self.async_get_contract(
                service, protocol=protocol, version=version,
            )
            disabled = disabled_contract_tools(contract)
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


class MCPServiceClient:
    """Keep one compatible MCP replica selected for a logical service."""

    def __init__(self, pool: "MCPClientPool", *, owned: bool = False, logger=None):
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
        self._tools = {}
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
    def tools(self):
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

    def retain(self) -> "MCPServiceClient":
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
        self._tools = {tool.name: tool for tool in tools}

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

    async def list_tools(self):
        client = await self._ensure()
        self.logger.debug(
            "Listing MCP tools: service=%s instance=%s tools=%d",
            self._service, client._polaris_instance_id, len(self._tools),
        )
        return list(self._tools.values())

    async def list_raw_tools(self):
        client = await self._ensure()
        return await client.list_raw_tools()

    async def get_tool(self, name: str):
        await self._ensure()
        tool = self._tools.get(name)
        if tool is None:
            raise ValueError(f"Tool {name!r} not found in MCP server {self._name!r}")
        return tool

    async def _handle_tool_failure(self, client, error):
        if is_connection_error(error):
            # Retire the failed replica for future calls; never replay this one.
            await self._pool.invalidate_client(client)
            if self._current is client:
                self._current = None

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

class MCPClientPool:
    """Maintain one MCP client per watched healthy Polaris instance."""

    def __init__(self, resolver: MCPResolver, service: str, **client_options):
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
        self._clients: dict[MCPPoolKey, object] = {}
        self._contract_filters: dict[tuple[str, str], tuple[str, ...]] = {}
        self._watch = None
        self._watch_token = None
        self._refresh_event = asyncio.Event()
        self._task = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._cursor = 0
        self._toolkit_clients: list[MCPServiceClient] = []
        self._idle = False

    @property
    def clients(self):
        return tuple(self._clients.values())

    def service_client(self, client_type=MCPServiceClient, *, owned=False, logger=None):
        """Return a stable logical client that follows this pool's replicas."""
        if self._closed:
            raise RuntimeError("MCP client pool is closed")
        client = client_type(self, owned=owned, logger=logger)
        self._toolkit_clients.append(client)
        return client

    def _unregister_toolkit_client(self, client: MCPServiceClient):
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

    async def release_all_for_idle(self, client: MCPServiceClient) -> bool:
        """Drop every physical connection for a sole idle toolkit client."""
        return await await_completion(self._release_all_for_idle(client))

    async def _release_all_for_idle(self, client: MCPServiceClient) -> bool:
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

            next_clients: dict[MCPPoolKey, object] = {}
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
