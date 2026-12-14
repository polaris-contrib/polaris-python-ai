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

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolBase, Toolkit
from polaris.pkg.model.skill import (
    SkillDownloadResponse,
    SkillListResponse,
    SkillResource,
    SkillVersionInfo,
)

from polaris_ai.agentscope import PolarisAgentConfig, PolarisAgentRuntime
from polaris_ai.agentscope.config import (
    PolarisA2AConfig,
    PolarisA2ARegistryConfig,
    PolarisMCPConfig,
    PolarisSkillConfig,
)
from polaris_ai.agentscope.middleware import PolarisDynamicSkillMiddleware
from polaris_ai.log import PolarisAILogOptions
from tests._support import FakeContext, FakeEngine, skill_zip


def test_runtime_composes_skill_loader_and_borrowed_context_is_not_destroyed():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(
        namespace="production",
        addresses=("registry:8091",),
        skill=PolarisSkillConfig(addresses=("registry:8094",)),
        a2a=PolarisA2AConfig(enabled=False),
    )
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    assert runtime.skill_loader is not None
    assert runtime.resolver is None
    assert runtime.registrar is None
    assert runtime.provider.context is context
    runtime.close()
    runtime.close()
    assert not context.is_destroy()


def test_runtime_owns_ai_loggers_and_closes_them(tmp_path):
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(a2a=PolarisA2AConfig(enabled=False))
    runtime = PolarisAgentRuntime(
        config,
        sdk_context=context,
        ai_log_options=PolarisAILogOptions(log_dir=tmp_path, max_age_days=0),
    )
    assert runtime.ai_logger is not None
    assert runtime.skill_loader.logger._manager is runtime.ai_logger
    path = tmp_path / "base" / "polaris-ai-base-fake-client.log"
    assert path.is_file()
    runtime.close()
    assert "Initialized Polaris AI runtime" in path.read_text(encoding="utf-8")

    replacement = PolarisAgentRuntime(
        config,
        sdk_context=context,
        ai_log_options=PolarisAILogOptions(log_dir=tmp_path, max_age_days=0),
    )
    replacement.close()


def test_runtime_closes_owned_context_and_adapter_resources():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(a2a=PolarisA2AConfig(enabled=False))
    with patch("polaris_ai.agentscope.context.init_context_by_config", return_value=context):
        runtime = PolarisAgentRuntime(config)
    assert runtime.context.owns_context
    runtime.close()
    assert context.is_destroy()


def test_runtime_allows_empty_registry_service_token():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig()
    with patch("polaris_ai.agentscope.context.init_context_by_config", return_value=context):
        runtime = PolarisAgentRuntime(config)
    assert runtime.registrar is not None
    assert runtime.registrar.service_token == ""
    runtime.close()
    assert context.is_destroy()


def test_runtime_passes_a2a_registration_port_to_registrar():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(
        a2a=PolarisA2AConfig(
            registry=PolarisA2ARegistryConfig(registration_port=18080),
        ),
    )
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    assert runtime.registrar.registration_port == 18080
    runtime.close()


def test_runtime_owns_created_mcp_clients():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(
        a2a=PolarisA2AConfig(enabled=False),
        mcp=PolarisMCPConfig(enabled=True),
    )
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    client = SimpleNamespace(name="search-mcp", closed=False)

    async def close():
        client.closed = True

    async def create(service, **options):
        return client

    client.close = close
    with patch.object(
        runtime.mcp_resolver,
        "async_create_toolkit_client",
        side_effect=create,
    ):
        created = asyncio.run(runtime.create_mcp_client("search-mcp"))
    assert created is client
    runtime.close()
    assert client.closed


def test_runtime_creates_and_closes_stdio_client():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(a2a=PolarisA2AConfig(enabled=False))
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    client = runtime.create_stdio_client(
        name="local",
        command="python",
        startup_timeout=0.1,
    )
    assert client in runtime._mcp_clients
    runtime.close()
    assert client._closed


def test_runtime_close_during_mcp_creation_releases_the_client():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(
        a2a=PolarisA2AConfig(enabled=False),
        mcp=PolarisMCPConfig(enabled=True),
    )
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    client = SimpleNamespace(name="search-mcp", closed=False)
    started = asyncio.Event()
    release = asyncio.Event()

    async def close():
        client.closed = True

    async def create(service, **options):
        started.set()
        await release.wait()
        return client

    client.close = close

    async def scenario():
        with patch.object(
            runtime.mcp_resolver,
            "async_create_toolkit_client",
            side_effect=create,
        ):
            creating = asyncio.create_task(runtime.create_mcp_client("search-mcp"))
            await started.wait()
            runtime.close()
            release.set()
            with pytest.raises(RuntimeError, match="closed"):
                await creating
            await runtime.async_close()
        assert client.closed
        assert runtime._mcp_clients == []

    asyncio.run(scenario())


def test_runtime_close_does_not_wait_for_the_mcp_caller_task():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(
        a2a=PolarisA2AConfig(enabled=False),
        mcp=PolarisMCPConfig(enabled=True),
    )
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    client = SimpleNamespace(name="search-mcp", closed=False)
    started = asyncio.Event()
    release = asyncio.Event()
    caught = asyncio.Event()
    caller_release = asyncio.Event()

    async def close():
        client.closed = True

    async def create(service, **options):
        started.set()
        await release.wait()
        return client

    client.close = close

    async def caller():
        try:
            await runtime.create_mcp_client("search-mcp")
        except RuntimeError as error:
            assert "closed" in str(error)
            caught.set()
        await caller_release.wait()

    async def scenario():
        with patch.object(
            runtime.mcp_resolver,
            "async_create_toolkit_client",
            side_effect=create,
        ):
            creating = asyncio.create_task(caller())
            await started.wait()
            runtime.close()
            release.set()
            await asyncio.wait_for(caught.wait(), 2)
            await asyncio.wait_for(runtime.async_close(), 2)
            assert client.closed
            caller_release.set()
            await creating

    asyncio.run(scenario())


def test_attach_to_agent_builds_toolkit_and_dynamic_middleware():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(a2a=PolarisA2AConfig(enabled=False))
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    with patch("agentscope.agent.Agent") as agent:
        runtime.create_agent(name="weather-agent", system_prompt="Use skills", model="model")
    assert agent.call_args.kwargs["toolkit"] is runtime.skill_toolkit
    assert isinstance(agent.call_args.kwargs["middlewares"][-1], PolarisDynamicSkillMiddleware)
    runtime.close()


def test_attach_to_agent_can_be_disabled():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(
        a2a=PolarisA2AConfig(enabled=False),
        skill=PolarisSkillConfig(attach_to_agent=False),
    )
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    assert runtime.skill_toolkit is None
    with patch("agentscope.agent.Agent") as agent:
        runtime.create_agent(name="weather-agent", system_prompt="No skills", model="model")
    assert agent.call_args.kwargs["toolkit"] is None
    assert agent.call_args.kwargs["middlewares"] == []
    runtime.close()


def test_attach_to_agent_merges_loader_into_custom_toolkit():
    class EchoTool(ToolBase):
        name = "echo"
        description = "Echo input"
        input_schema = {"type": "object", "properties": {}}
        is_concurrency_safe = True
        is_read_only = True

        async def call(self, **kwargs):
            return kwargs

        async def check_permissions(self, tool_input, context):
            return PermissionDecision(
                behavior=PermissionBehavior.ALLOW,
                message="Allowed by the test tool",
            )

    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(a2a=PolarisA2AConfig(enabled=False))
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    toolkit = Toolkit(tools=[EchoTool()])
    with patch("agentscope.agent.Agent") as agent:
        runtime.create_agent(
            name="weather-agent", system_prompt="Use skills", model="model", toolkit=toolkit,
        )
        runtime.create_agent(
            name="weather-agent", system_prompt="Use skills", model="model", toolkit=toolkit,
        )

    assert agent.call_args.kwargs["toolkit"] is toolkit
    basic = next(group for group in toolkit.tool_groups if group.name == "basic")
    assert basic.tools
    assert runtime.skill_loader not in basic.skills_or_loaders
    assert len(basic.skills_or_loaders) == 1
    runtime.close()


def test_reusing_custom_toolkit_after_snapshot_does_not_readd_original_loader():
    async def scenario():
        engine = FakeEngine()
        engine.pages = [
            SkillListResponse(
                total=1,
                resources=[SkillResource(
                    name="weather",
                    version_info=SkillVersionInfo(active_version="v1"),
                )],
            )
        ]
        engine.downloads[("weather", "v1")] = SkillDownloadResponse(
            version="v1",
            content_type="application/zip",
            data=skill_zip(name="weather"),
        )
        context = FakeContext(engine)
        runtime = PolarisAgentRuntime(
            PolarisAgentConfig(
                a2a=PolarisA2AConfig(enabled=False),
                skill=PolarisSkillConfig(refresh_interval=0),
            ),
            sdk_context=context,
        )
        toolkit = Toolkit()

        async def next_handler():
            yield "reply"

        with patch("agentscope.agent.Agent") as agent:
            runtime.create_agent(
                name="weather-agent",
                system_prompt="Use skills",
                model="model",
                toolkit=toolkit,
            )
        first_middleware = agent.call_args.kwargs["middlewares"][-1]
        bound_agent = SimpleNamespace(toolkit=toolkit)
        [event async for event in first_middleware.on_reply(
            bound_agent, {}, next_handler,
        )]

        engine.pages = [RuntimeError("Polaris unavailable")]
        with patch("agentscope.agent.Agent") as agent:
            runtime.create_agent(
                name="weather-agent",
                system_prompt="Use skills",
                model="model",
                toolkit=toolkit,
            )
        second_middleware = agent.call_args.kwargs["middlewares"][-1]
        [event async for event in second_middleware.on_reply(
            bound_agent, {}, next_handler,
        )]
        instructions = await toolkit.get_skill_instructions()
        basic = toolkit.tool_groups[0]

        assert "weather" in instructions
        assert runtime.skill_loader not in basic.skills_or_loaders
        assert len(basic.skills_or_loaders) == 1
        runtime.close()
        await runtime.async_close()

    asyncio.run(scenario())


def test_runtime_builds_mcp_resolver_only_when_enabled():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(
        a2a=PolarisA2AConfig(enabled=False),
        skill=PolarisSkillConfig(enabled=False),
        mcp=PolarisMCPConfig(enabled=True, scheme="https", timeout=5),
    )
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    assert runtime.mcp_resolver is not None
    assert runtime.mcp_resolver.scheme == "https"
    assert runtime.mcp_resolver.timeout == 5
    runtime.close()


def test_cancelled_async_close_still_closes_owned_context():
    asyncio.run(_cancelled_async_close_still_closes_owned_context())


def test_close_inside_a_loop_keeps_one_awaitable_ordered_shutdown():
    asyncio.run(_close_inside_a_loop_keeps_one_awaitable_ordered_shutdown())


async def _close_inside_a_loop_keeps_one_awaitable_ordered_shutdown():
    events = []

    class Client:
        name = "search-mcp"

        async def close(self):
            events.append("mcp")

    class OwnedContext:
        async def async_close(self):
            events.append("context")

    runtime = object.__new__(PolarisAgentRuntime)
    runtime.registrar = None
    runtime.resolver = None
    runtime.skill_loader = None
    runtime.context = OwnedContext()
    runtime._mcp_clients = [Client()]
    runtime._mcp_idle_task = None
    runtime._mcp_creating = set()
    runtime._close_task = None
    runtime._closed = False

    runtime.close()
    assert events == []

    await runtime.async_close()
    assert events == ["mcp", "context"]
    await runtime.async_close()
    assert events == ["mcp", "context"]


async def _cancelled_async_close_still_closes_owned_context():
    started = asyncio.Event()
    release = asyncio.Event()

    class Registrar:
        async def async_close(self):
            started.set()
            await release.wait()

    class OwnedContext:
        closed = False

        async def async_close(self):
            self.closed = True

    runtime = object.__new__(PolarisAgentRuntime)
    runtime.registrar = Registrar()
    runtime.resolver = None
    runtime.skill_loader = None
    runtime.context = OwnedContext()
    runtime._closed = False

    closing = asyncio.create_task(runtime.async_close())
    await started.wait()
    closing.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await closing

    assert runtime.context.closed
    assert runtime._closed
    await runtime.async_close()
