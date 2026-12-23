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

"""Compose the Polaris AgentScope adapters from application options."""

import asyncio

from polaris.api.log import LogOptions

from polaris_ai._async import await_completion, drain_task
from polaris_ai.a2a import PolarisA2ARegistrar, PolarisA2AResolver
from polaris_ai.a2a.auto_discovery import (
    DEFAULT_INVOCATION_TIMEOUT_SECONDS,
    PolarisAutoDiscovery,
)
from polaris_ai.agentscope.auto_discovery import (
    PolarisAutoDiscoveryMiddleware,
    PolarisAutoDiscoveryTools,
    build_auto_discovery_toolkit,
    copy_toolkit,
)
from polaris_ai.agentscope.config import PolarisAgentConfig
from polaris_ai.agentscope.context import PolarisAgentContext
from polaris_ai.agentscope.middleware import (
    PolarisDynamicSkillMiddleware,
    get_shared_snapshot_loader,
)
from polaris_ai.agentscope.skill import PolarisSkillLoader
from polaris_ai.log import PolarisAILogOptions, configure_ai_logging


class PolarisAgentRuntime:
    """Own configured adapters while preserving borrowed-context semantics."""

    def __init__(
        self,
        config: PolarisAgentConfig,
        *,
        sdk_context=None,
        log_options: LogOptions | None = None,
        ai_log_options: PolarisAILogOptions | None = None,
    ):
        if not isinstance(config, PolarisAgentConfig):
            raise TypeError("config must be a PolarisAgentConfig")
        if not config.enabled:
            raise ValueError("Polaris AgentScope integration is disabled")
        self.config = config
        self.context = None
        self.ai_logger = None
        self.skill_loader: PolarisSkillLoader | None = None
        self.resolver: PolarisA2AResolver | None = None
        self.registrar: PolarisA2ARegistrar | None = None
        self.auto_discovery: PolarisAutoDiscovery | None = None
        self._auto_discovery_controllers: list[PolarisAutoDiscovery] = []
        self.mcp_resolver = None
        self._skill_toolkit = None
        self._mcp_clients = []
        self._mcp_creating: set[asyncio.Task] = set()
        self._mcp_idle_task = None
        self._close_task = None
        self._closed = False
        try:
            self.context = PolarisAgentContext(
                config.namespace,
                address=config.addresses,
                connector_token=config.connector_token,
                skill_address=config.skill.addresses,
                log_options=log_options,
                sdk_context=sdk_context,
            )
            if ai_log_options is not None:
                client_id_getter = getattr(self.context.context, "get_client_id", None)
                client_id = (
                    client_id_getter() if callable(client_id_getter)
                    else f"runtime-{id(self.context.context)}"
                )
                self.ai_logger = configure_ai_logging(client_id, ai_log_options)
            if config.skill.enabled:
                self.skill_loader = PolarisSkillLoader(
                    self.context.context,
                    config.namespace,
                    service_name=(
                        config.skill.mounted_service_name if config.skill.mounted_enabled else ""
                    ),
                    names=config.skill.names,
                    version=config.skill.version,
                    list_limit=config.skill.list_limit,
                    max_skills=config.skill.max_skills,
                    refresh_interval=config.skill.refresh_interval,
                    failure_threshold=config.skill.failure_threshold,
                    cache_max_age=config.skill.cache_max_age,
                    logger=self._category_logger("skill"),
                )
            if config.a2a.enabled and config.a2a.discovery.enabled:
                self.resolver = PolarisA2AResolver(
                    self.context.context, config.namespace,
                    fallback_ttl=config.a2a.discovery.fallback_ttl,
                    max_callers=config.a2a.discovery.max_callers,
                    logger=self._category_logger("a2a"),
                )
            if config.a2a.enabled and config.a2a.registry.enabled:
                self.registrar = PolarisA2ARegistrar(
                    self.context.context,
                    config.namespace,
                    service_token=config.service_token,
                    ttl=config.a2a.registry.ttl,
                    registration_port=config.a2a.registry.registration_port,
                    logger=self._category_logger("a2a"),
                )
            if config.mcp.enabled:
                from polaris_ai.agentscope.mcp import PolarisMCPResolver

                self.mcp_resolver = PolarisMCPResolver(
                    self.context.context,
                    config.namespace,
                    caller_service=config.mcp.caller_service,
                    labels=config.mcp.labels,
                    protocol_version=config.mcp.protocol_version,
                    scheme=config.mcp.scheme,
                    timeout=config.mcp.timeout,
                    filter_contract=config.mcp.filter_contract,
                    headers=dict(config.mcp.headers),
                    logger=self._category_logger("mcp"),
                    metrics_logger=self._category_logger("metrics"),
                )
            if config.a2a.enabled and config.a2a.auto_discovery.enabled:
                self.auto_discovery = self.create_auto_discovery()
            if self.ai_logger is not None:
                self.ai_logger.get_logger("base").info(
                    "Initialized Polaris AI runtime: namespace=%s skill=%s "
                    "a2aRegistry=%s a2aDiscovery=%s autoDiscovery=%s mcp=%s",
                    config.namespace, config.skill.enabled,
                    config.a2a.enabled and config.a2a.registry.enabled,
                    config.a2a.enabled and config.a2a.discovery.enabled,
                    bool(config.a2a.enabled and config.a2a.auto_discovery.enabled),
                    config.mcp.enabled,
                )
                self.ai_logger.get_logger("base").debug(
                    "Polaris AI runtime settings: addresses=%s skillMounted=%s "
                    "skillNames=%d mcpScheme=%s",
                    config.addresses, config.skill.mounted_enabled,
                    len(config.skill.names), config.mcp.scheme or "<instance>",
                )
        except BaseException:
            self.close()
            raise

    def _category_logger(self, category):
        ai_logger = getattr(self, "ai_logger", None)
        return ai_logger.get_logger(category) if ai_logger is not None else None

    def _log_close_start(self):
        ai_logger = getattr(self, "ai_logger", None)
        if ai_logger is None:
            return
        ai_logger.get_logger("base").info(
            "Closing Polaris AI runtime: namespace=%s", self.config.namespace,
        )

    @property
    def provider(self):
        return self.context.provider

    @property
    def consumer(self):
        return self.context.consumer

    @property
    def skill(self):
        return self.context.skill

    @property
    def skill_toolkit(self):
        """Build the Toolkit selected by ``skill.attach_to_agent``."""
        self._check_open()
        if (not self.config.skill.enabled or not self.config.skill.attach_to_agent
                or self.skill_loader is None):
            return None
        if self._skill_toolkit is None:
            from agentscope.tool import Toolkit

            self._skill_toolkit = Toolkit(skills_or_loaders=[self.skill_loader])
        return self._skill_toolkit

    def _attach_skill_loader(self, toolkit):
        for group in toolkit.tool_groups:
            if group.name == "basic":
                snapshot = get_shared_snapshot_loader(self.skill_loader)
                if snapshot is not None:
                    normalized = []
                    snapshot_present = False
                    for item in group.skills_or_loaders:
                        if item is self.skill_loader:
                            continue
                        if item is snapshot:
                            if snapshot_present:
                                continue
                            snapshot_present = True
                        normalized.append(item)
                    if not snapshot_present:
                        normalized.append(snapshot)
                    group.skills_or_loaders[:] = normalized
                    return
                if self.skill_loader not in group.skills_or_loaders:
                    group.skills_or_loaders.append(self.skill_loader)
                return
        raise ValueError("Toolkit has no basic tool group")

    def create_auto_discovery(self, *, static_target_matcher=None, static_fallback=None,
                              protocol_binding: str = "", self_service: str = "",
                              invocation_timeout: float = DEFAULT_INVOCATION_TIMEOUT_SECONDS,
                              ) -> PolarisAutoDiscovery:
        """Create one runtime-owned auto-discovery controller.

        Static matching and fallback policies are supplied by the application;
        the framework never invents them.
        """
        self._check_open()
        config = self.config
        if not (config.a2a.enabled and config.a2a.auto_discovery.enabled):
            raise RuntimeError("A2A auto discovery is disabled for this PolarisAgentRuntime")
        controller = PolarisAutoDiscovery(
            self.context.agent_discovery,
            config.namespace,
            max_candidates=config.a2a.auto_discovery.max_candidates,
            max_hops=config.a2a.auto_discovery.max_hops,
            self_service=self_service,
            protocol_binding=protocol_binding,
            static_target_matcher=static_target_matcher,
            static_fallback=static_fallback,
            logger=self._category_logger("a2a"),
            invocation_timeout=invocation_timeout,
        )
        self._auto_discovery_controllers.append(controller)
        return controller

    def create_agent(self, *, name: str, system_prompt: str, model, toolkit=None,
                     middlewares=(), auto_discovery=None, **kwargs):
        """Create a native Agent with configured Polaris adapters attached."""
        self._check_open()
        from agentscope.agent import Agent

        selected_toolkit = toolkit
        selected_middlewares = list(middlewares)
        controller = None
        if self.config.a2a.enabled and self.config.a2a.auto_discovery.enabled:
            if auto_discovery is False:
                controller = None
            elif auto_discovery is None:
                # The shared controller excludes each agent through its run binding.
                controller = self.auto_discovery or self.create_auto_discovery()
            elif isinstance(auto_discovery, PolarisAutoDiscovery):
                controller = auto_discovery
            else:
                raise TypeError(
                    "auto_discovery must be None, False or a PolarisAutoDiscovery controller",
                )
        elif auto_discovery not in (None, False):
            raise RuntimeError("A2A auto discovery is disabled for this PolarisAgentRuntime")

        skill_attach = (self.config.skill.enabled and self.config.skill.attach_to_agent
                        and self.skill_loader is not None)
        if skill_attach:
            if selected_toolkit is None:
                selected_toolkit = self.skill_toolkit
                if controller is not None:
                    # Never mutate the runtime-shared skill Toolkit.
                    selected_toolkit = copy_toolkit(selected_toolkit)
            else:
                if controller is not None:
                    selected_toolkit = copy_toolkit(selected_toolkit)
                self._attach_skill_loader(selected_toolkit)
            selected_middlewares.append(PolarisDynamicSkillMiddleware(
                self.skill_loader,
                logger=self._category_logger("agentscope"),
            ))
        if controller is not None:
            tools = PolarisAutoDiscoveryTools(controller, logger=self._category_logger("a2a"))
            selected_toolkit = build_auto_discovery_toolkit(selected_toolkit, tools.tools)
            selected_middlewares.append(PolarisAutoDiscoveryMiddleware(
                controller,
                tools=tools,
                credential_provider=self.context.discovery_credential,
                logger=self._category_logger("a2a"),
            ))
        return Agent(
            name=name,
            system_prompt=system_prompt,
            model=model,
            toolkit=selected_toolkit,
            middlewares=selected_middlewares,
            **kwargs,
        )

    async def create_mcp_client(self, service: str, **client_options):
        """Create a stable MCP client owned and closed by this runtime."""
        self._check_open()
        if self.mcp_resolver is None:
            raise RuntimeError("MCP is disabled for this PolarisAgentRuntime")
        operation = asyncio.create_task(
            self._create_mcp_client(service, client_options),
            name=f"polaris-mcp-create-{service}",
        )
        self._mcp_creating.add(operation)
        try:
            return await asyncio.shield(operation)
        except asyncio.CancelledError:
            await drain_task(operation)
            raise
        finally:
            self._mcp_creating.discard(operation)

    async def _create_mcp_client(self, service, client_options):
        client = await self.mcp_resolver.async_create_toolkit_client(
            service, **client_options,
        )
        if self._closed:
            # close() ran while the pool was starting and cannot see this
            # client, so release the pool and its watch here.
            try:
                await await_completion(self._close_mcp_client(client))
            except Exception as error:
                logger = self._category_logger("mcp")
                if logger is not None:
                    logger.warning_throttled(
                        ("close-mcp", getattr(client, "name", "")),
                        "Failed to close MCP client %s: %s",
                        getattr(client, "name", ""), error,
                    )
            raise RuntimeError("PolarisAgentRuntime is closed")
        self._mcp_clients.append(client)
        self._ensure_mcp_idle_task()
        return client

    def create_stdio_client(self, **options):
        """Create a local stdio MCP client owned and closed by this runtime."""
        self._check_open()
        from polaris_ai.agentscope.mcp import PolarisStdioMCPClient

        client = PolarisStdioMCPClient(
            logger=self._category_logger("mcp"), **options,
        )
        self._mcp_clients.append(client)
        return client

    async def recycle_idle_mcp(self, timeout: float):
        """Release idle physical MCP connections created by this runtime."""
        recycled = 0
        for client in tuple(self._mcp_clients):
            recycle = getattr(client, "recycle_idle", None)
            if callable(recycle) and await recycle(timeout):
                recycled += 1
        return recycled

    def _ensure_mcp_idle_task(self):
        timeout = self.config.mcp.idle_timeout
        if timeout <= 0 or self._mcp_idle_task is not None or self._closed:
            return
        self._mcp_idle_task = asyncio.create_task(
            self._run_mcp_idle_recycler(timeout),
            name="polaris-mcp-idle-recycler",
        )

    async def _run_mcp_idle_recycler(self, timeout: float):
        while not self._closed:
            await asyncio.sleep(timeout)
            if self._closed:
                return
            try:
                recycled = await self.recycle_idle_mcp(timeout)
            except Exception as error:
                logger = self._category_logger("mcp")
                if logger is not None:
                    logger.warning_throttled(
                        ("mcp-idle-recycle",),
                        "Failed to recycle idle MCP clients: %s", error,
                    )
            else:
                if recycled:
                    logger = self._category_logger("mcp")
                    if logger is not None:
                        logger.debug("Recycled %d idle MCP client(s)", recycled)

    def _check_open(self):
        if getattr(self, "_closed", True):
            raise RuntimeError("PolarisAgentRuntime is closed")

    async def _close_adapters(self):
        for controller in list(getattr(self, "_auto_discovery_controllers", ())):
            try:
                controller.close()
            except Exception as error:
                logger = self._category_logger("a2a")
                if logger is not None:
                    logger.warning_throttled(
                        ("close-auto-discovery", self.config.namespace),
                        "Failed to close auto discovery controller: %s", error,
                    )
        self._auto_discovery_controllers = []
        if self.registrar is not None:
            await self.registrar.async_close()
        if self.resolver is not None:
            await self.resolver.async_close()
        if self.skill_loader is not None:
            await self.skill_loader.async_close()
        await self._close_mcp_clients()

    @staticmethod
    async def _close_mcp_client(client):
        close = getattr(client, "_close_owned_pool", client.close)
        await close()

    async def _close_mcp_clients(self):
        task = getattr(self, "_mcp_idle_task", None)
        self._mcp_idle_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        clients = tuple(getattr(self, "_mcp_clients", ()))
        self._mcp_clients = []
        for client in clients:
            try:
                await self._close_mcp_client(client)
            except Exception as error:
                logger = self._category_logger("mcp")
                if logger is not None:
                    logger.warning_throttled(
                        ("close-mcp", getattr(client, "name", "")),
                        "Failed to close MCP client %s: %s",
                        getattr(client, "name", ""), error,
                    )

    async def _close_all_async(self):
        while True:
            creating = tuple(
                task for task in getattr(self, "_mcp_creating", ())
                if task is not asyncio.current_task()
            )
            if not creating:
                break
            await asyncio.gather(*creating, return_exceptions=True)
        try:
            await self._close_adapters()
        finally:
            try:
                context = getattr(self, "context", None)
                if context is not None:
                    await context.async_close()
            finally:
                ai_logger = getattr(self, "ai_logger", None)
                if ai_logger is not None:
                    await ai_logger.async_close()

    def _start_close(self):
        if getattr(self, "_closed", True):
            return getattr(self, "_close_task", None)
        self._log_close_start()
        self._closed = True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self._close_all_async())
            return None
        self._close_task = loop.create_task(
            self._close_all_async(), name="polaris-agent-runtime-close",
        )
        return self._close_task

    def close(self):
        """Start one ordered close; await ``async_close`` from a running loop."""
        self._start_close()

    async def async_close(self):
        task = getattr(self, "_close_task", None)
        if task is None:
            if getattr(self, "_closed", True):
                return
            task = self._start_close()
        if task is None:
            return
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await drain_task(task)
            raise

    def __enter__(self):
        self._check_open()
        return self

    def __exit__(self, *_):
        self.close()

    async def __aenter__(self):
        self._check_open()
        return self

    async def __aexit__(self, *_):
        await self.async_close()
