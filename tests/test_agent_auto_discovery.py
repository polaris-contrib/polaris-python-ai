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

"""AgentScope integration: config, runtime assembly, visibility, permissions and HITL."""

import asyncio
import functools
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from agentscope.event import (
    ReplyEndEvent,
    ReplyStartEvent,
    RequireUserConfirmEvent,
    UserConfirmResultEvent,
)
from agentscope.message import UserMsg
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import ToolBase, Toolkit

from polaris_ai.a2a.auto_discovery import (
    DISCOVER_AGENTS_TOOL_NAME,
    INVOKE_AGENT_TOOL_NAME,
    PolarisAutoDiscovery,
)
from polaris_ai.a2a.chain import A2AChainContext
from polaris_ai.agentscope import (
    PolarisA2AAutoDiscoveryConfig,
    PolarisAutoDiscoveryMiddleware,
    PolarisAutoDiscoveryTools,
    PolarisAgentConfig,
    PolarisAgentRuntime,
)
from polaris_ai.agentscope.auto_discovery import (
    get_auto_discovery_binding,
)
from polaris_ai.agentscope.config import PolarisA2AConfig, PolarisSkillConfig
from tests._support import FakeContext, FakeEngine
from tests.test_a2a_auto_discovery import FakeDiscoveryAPI, FakeInvoker


def async_test(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        return asyncio.run(func(*args, **kwargs))

    return wrapper


def make_controller(api=None, invoker=None, **kwargs):
    api = api or FakeDiscoveryAPI()
    invoker = invoker or FakeInvoker()
    return PolarisAutoDiscovery(api, namespace="ns", invoker=invoker, **kwargs), api, invoker


def test_agent_context_discovery_credential_hashes_connector_settings():
    from polaris.pkg.config.api import Configuration
    from polaris.pkg.model.agent_discovery import agent_discovery_cache_scope
    from polaris_ai.agentscope.context import PolarisAgentContext

    config = Configuration()
    config.set_default()
    connector = config.get_global().get_server_connector()
    connector.addresses = ["registry:8091"]
    connector.token = "secret"
    connector.protocol = "grpc"

    class FakeSDKContext:
        def __init__(self):
            self.config = config

        def is_destroy(self):
            return False

    manager = PolarisAgentContext(sdk_context=FakeSDKContext())
    try:
        credential = manager.discovery_credential()
        assert credential == agent_discovery_cache_scope(
            "secret", "grpc", ["registry:8091"],
        )
        assert "secret" not in credential
        assert manager.agent_discovery is not None
    finally:
        manager.close()


@async_test
async def test_static_a2a_chain_interceptor_replaces_headers_and_keeps_other_headers():
    from a2a.client import ClientCallContext
    from polaris_ai.a2a.chain import CHAIN_ID_HEADER, HOP_COUNT_HEADER, MAX_HOPS_HEADER
    from polaris_ai.agentscope.a2a import _ChainHeadersInterceptor

    chain = A2AChainContext("chain-9", 2, 3)
    interceptor = _ChainHeadersInterceptor({"chain": chain})
    args = SimpleNamespace(context=ClientCallContext(service_parameters={
        "x-polaris-agent-chain-id": "forged",
        "X-Other": "keep",
    }))
    await interceptor.before(args)
    parameters = args.context.service_parameters
    assert parameters[CHAIN_ID_HEADER] == "chain-9"
    assert parameters[HOP_COUNT_HEADER] == "2"
    assert parameters[MAX_HOPS_HEADER] == "3"
    assert parameters["X-Other"] == "keep"
    assert [key for key in parameters
            if key.lower() == CHAIN_ID_HEADER.lower()] == [CHAIN_ID_HEADER]


def test_config_defaults_and_environment_variables():
    config = PolarisAgentConfig.from_env({}, agent_name="coordinator")
    assert config.a2a.auto_discovery.enabled is False
    assert config.a2a.auto_discovery.namespaces == ()
    assert config.a2a.auto_discovery.max_candidates == 10
    assert config.a2a.auto_discovery.max_hops == 3

    enabled = PolarisAgentConfig.from_env({
        "POLARIS_AI_NAMESPACE": "production",
        "POLARIS_AI_A2A_AUTO_DISCOVERY_ENABLED": "true",
        "POLARIS_AI_A2A_AUTO_DISCOVERY_NAMESPACES": "production",
        "POLARIS_AI_A2A_AUTO_DISCOVERY_MAX_CANDIDATES": "5",
        "POLARIS_AI_A2A_AUTO_DISCOVERY_MAX_HOPS": "5",
    })
    assert enabled.a2a.auto_discovery.enabled
    assert enabled.a2a.auto_discovery.namespaces == ("production",)
    assert enabled.a2a.auto_discovery.max_candidates == 5
    assert enabled.a2a.auto_discovery.max_hops == 5


def test_config_validation_rejects_invalid_ranges_and_other_namespaces():
    with pytest.raises(ValueError):
        PolarisA2AAutoDiscoveryConfig(max_candidates=0)
    with pytest.raises(ValueError):
        PolarisA2AAutoDiscoveryConfig(max_candidates=11)
    with pytest.raises(ValueError):
        PolarisA2AAutoDiscoveryConfig(max_hops=0)
    with pytest.raises(ValueError):
        PolarisA2AAutoDiscoveryConfig(max_hops=6)
    with pytest.raises(ValueError):
        PolarisA2AAutoDiscoveryConfig(namespaces="ns")
    with pytest.raises(ValueError):
        PolarisAgentConfig(
            namespace="ns",
            a2a=PolarisA2AConfig(auto_discovery=PolarisA2AAutoDiscoveryConfig(
                enabled=True, namespaces=("other",),
            )),
        )
    with pytest.raises(ValueError):
        PolarisAgentConfig(
            namespace="ns",
            a2a=PolarisA2AConfig(
                enabled=False,
                auto_discovery=PolarisA2AAutoDiscoveryConfig(enabled=True),
            ),
        )
    allowed = PolarisAgentConfig(
        namespace="ns",
        a2a=PolarisA2AConfig(auto_discovery=PolarisA2AAutoDiscoveryConfig(
            enabled=True, namespaces=("ns",),
        )),
    )
    assert allowed.a2a.auto_discovery.namespaces == ("ns",)


def test_runtime_disabled_does_not_register_auto_discovery_tools():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(
        namespace="ns",
        a2a=PolarisA2AConfig(enabled=False),
        skill=PolarisSkillConfig(attach_to_agent=False),
    )
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    assert runtime.auto_discovery is None
    with patch("agentscope.agent.Agent") as agent_cls:
        runtime.create_agent(name="coordinator", system_prompt="p", model="model")
    kwargs = agent_cls.call_args.kwargs
    assert kwargs["toolkit"] is None
    assert kwargs["middlewares"] == []
    runtime.close()


def test_runtime_attaches_tools_and_middleware_on_a_private_toolkit():
    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(
        namespace="ns",
        a2a=PolarisA2AConfig(auto_discovery=PolarisA2AAutoDiscoveryConfig(enabled=True)),
    )
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    try:
        assert runtime.auto_discovery is not None
        source = Toolkit()
        with patch("agentscope.agent.Agent") as agent_cls:
            runtime.create_agent(
                name="coordinator", system_prompt="p", model="model", toolkit=source,
            )
        kwargs = agent_cls.call_args.kwargs
        toolkit = kwargs["toolkit"]
        names = {tool.name for group in toolkit.tool_groups for tool in group.tools}
        assert {DISCOVER_AGENTS_TOOL_NAME, INVOKE_AGENT_TOOL_NAME} <= names
        source_names = {tool.name for group in source.tool_groups for tool in group.tools}
        assert DISCOVER_AGENTS_TOOL_NAME not in source_names
        assert isinstance(kwargs["middlewares"][-1], PolarisAutoDiscoveryMiddleware)
        # The runtime-shared skill toolkit never gains the discovery tools.
        with patch("agentscope.agent.Agent") as agent_cls:
            runtime.create_agent(name="coordinator", system_prompt="p", model="model")
        shared = agent_cls.call_args.kwargs["toolkit"]
        assert shared is not runtime.skill_toolkit
        shared_names = {tool.name for group in runtime.skill_toolkit.tool_groups
                        for tool in group.tools}
        assert DISCOVER_AGENTS_TOOL_NAME not in shared_names
        # Per-agent opt-out keeps an agent without the tools.
        with patch("agentscope.agent.Agent") as agent_cls:
            runtime.create_agent(
                name="plain", system_prompt="p", model="model", auto_discovery=False,
            )
        assert agent_cls.call_args.kwargs["toolkit"] is runtime.skill_toolkit
        assert not any(
            isinstance(item, PolarisAutoDiscoveryMiddleware)
            for item in agent_cls.call_args.kwargs["middlewares"]
        )
    finally:
        runtime.close()


def test_runtime_rejects_tool_name_conflicts():
    class ExistingTool(ToolBase):
        name = DISCOVER_AGENTS_TOOL_NAME
        description = "existing tool"
        input_schema = {"type": "object", "properties": {}}
        is_concurrency_safe = True
        is_read_only = True

        async def call(self, **kwargs):
            return kwargs

        async def check_permissions(self, tool_input, context):
            return PermissionDecision(PermissionBehavior.ALLOW, "ok")

    context = FakeContext(FakeEngine())
    config = PolarisAgentConfig(
        namespace="ns",
        a2a=PolarisA2AConfig(auto_discovery=PolarisA2AAutoDiscoveryConfig(enabled=True)),
        skill=PolarisSkillConfig(attach_to_agent=False),
    )
    runtime = PolarisAgentRuntime(config, sdk_context=context)
    try:
        with pytest.raises(ValueError, match="already defines"):
            runtime.create_agent(
                name="coordinator", system_prompt="p", model="model",
                toolkit=Toolkit(tools=[ExistingTool()]),
            )
    finally:
        runtime.close()


@async_test
async def test_middleware_filters_tools_and_runs_discovery_and_invocation():
    ctrl, api, invoker = make_controller()
    tools = PolarisAutoDiscoveryTools(ctrl)
    middleware = PolarisAutoDiscoveryMiddleware(ctrl, tools=tools)
    agent = SimpleNamespace(name="coordinator")
    schemas = [
        {"type": "function", "function": {"name": DISCOVER_AGENTS_TOOL_NAME}},
        {"type": "function", "function": {"name": INVOKE_AGENT_TOOL_NAME}},
        {"type": "function", "function": {"name": "echo"}},
    ]
    captured = {}

    async def next_handler():
        yield ReplyStartEvent(session_id="s", reply_id="r1", name="coordinator")
        captured["self_service"] = get_auto_discovery_binding().run.self_service

        async def model_next(**kwargs):
            return kwargs.get("tools", schemas)

        captured["visible"] = await middleware.on_model_call(
            agent, {"tools": schemas}, model_next,
        )

        async def permission_next():
            return PermissionDecision(PermissionBehavior.ALLOW, "framework allow")

        captured["permission"] = await middleware.on_check_permission(agent, {
            "tool_call": SimpleNamespace(name=DISCOVER_AGENTS_TOOL_NAME),
            "tool": tools.discover_tool,
        }, permission_next)
        chunk = await tools.discover_tool.call(query="billing refunds")
        discovered = json.loads(chunk.content[0].text)
        captured["discover"] = discovered
        candidate_id = discovered["candidates"][0]["candidate_id"]
        captured["candidate_id"] = candidate_id
        chunk = await tools.invoke_tool.call(candidate_id=candidate_id, task="refund order")
        captured["invoke"] = json.loads(chunk.content[0].text)
        # A second search invalidates the previous ID immediately.
        chunk = await tools.discover_tool.call(query="billing-refunds")
        second = json.loads(chunk.content[0].text)
        captured["second"] = second
        captured["stale"] = json.loads(
            (await tools.invoke_tool.call(candidate_id=candidate_id, task="x")).content[0].text,
        )
        fresh_id = second["candidates"][0]["candidate_id"]
        assert fresh_id != candidate_id
        captured["fresh"] = json.loads(
            (await tools.invoke_tool.call(
                candidate_id=fresh_id, task="refund order",
            )).content[0].text,
        )
        yield ReplyEndEvent(session_id="s", reply_id="r1")

    events = [
        event async for event in middleware.on_reply(
            agent, {"inputs": UserMsg(name="user", content="refund order 123")}, next_handler,
        )
    ]
    assert isinstance(events[-1], ReplyEndEvent)
    assert [item["function"]["name"] for item in captured["visible"]] == [
        DISCOVER_AGENTS_TOOL_NAME, INVOKE_AGENT_TOOL_NAME, "echo",
    ]
    assert captured["permission"].behavior == PermissionBehavior.ALLOW
    candidate = captured["discover"]["candidates"][0]
    assert set(candidate) == {"candidate_id", "name", "skills"}
    assert candidate["skills"] == []
    candidate_id = captured["candidate_id"]
    assert captured["invoke"] == {
        "status": "completed", "candidate_id": candidate_id,
        "text": "done", "task_id": "task-1",
    }
    assert captured["stale"] == {
        "status": "candidate_expired",
        "candidate_id": candidate_id,
        "message": "candidate is no longer current, run discover_agents again",
    }
    assert captured["fresh"]["status"] == "completed"
    # Only the real invocations touched instances and sent A2A requests.
    assert [call[0] for call in api.calls].count("instances") == 2
    assert len(invoker.sent) == 2
    assert captured["self_service"] == "coordinator"
    assert get_auto_discovery_binding() is None


@async_test
async def test_middleware_outside_run_hides_tools_and_denies_permission():
    ctrl, _, _ = make_controller()
    tools = PolarisAutoDiscoveryTools(ctrl)
    middleware = PolarisAutoDiscoveryMiddleware(ctrl, tools=tools)
    agent = SimpleNamespace(name="coordinator")
    schemas = [
        {"type": "function", "function": {"name": DISCOVER_AGENTS_TOOL_NAME}},
        {"type": "function", "function": {"name": "echo"}},
    ]

    async def model_next(**kwargs):
        return kwargs.get("tools", schemas)

    visible = await middleware.on_model_call(agent, {"tools": schemas}, model_next)
    assert [item["function"]["name"] for item in visible] == ["echo"]

    async def permission_next():
        return PermissionDecision(PermissionBehavior.ALLOW, "framework allow")

    decision = await middleware.on_check_permission(agent, {
        "tool_call": SimpleNamespace(name=DISCOVER_AGENTS_TOOL_NAME),
        "tool": tools.discover_tool,
    }, permission_next)
    assert decision.behavior == PermissionBehavior.DENY
    with pytest.raises(RuntimeError):
        await tools.discover_tool.call(query="billing")


@async_test
async def test_static_target_match_hides_tools_and_blocks_catalog_access():
    ctrl, api, invoker = make_controller(
        static_target_matcher=lambda task: "static" in task,
    )
    tools = PolarisAutoDiscoveryTools(ctrl)
    middleware = PolarisAutoDiscoveryMiddleware(ctrl, tools=tools)
    agent = SimpleNamespace(name="coordinator")
    schemas = [
        {"type": "function", "function": {"name": DISCOVER_AGENTS_TOOL_NAME}},
        {"type": "function", "function": {"name": "echo"}},
    ]
    captured = {}

    async def next_handler():
        yield ReplyStartEvent(session_id="s", reply_id="r1", name="coordinator")

        async def model_next(**kwargs):
            return kwargs.get("tools", schemas)

        captured["visible"] = await middleware.on_model_call(
            agent, {"tools": schemas}, model_next,
        )

        async def permission_next():
            return PermissionDecision(PermissionBehavior.ALLOW, "framework allow")

        captured["decision"] = await middleware.on_check_permission(agent, {
            "tool_call": SimpleNamespace(name=DISCOVER_AGENTS_TOOL_NAME),
            "tool": tools.discover_tool,
        }, permission_next)
        with pytest.raises(PermissionError):
            await tools.discover_tool.call(query="billing")
        yield ReplyEndEvent(session_id="s", reply_id="r1")

    [event async for event in middleware.on_reply(
        agent, {"inputs": UserMsg(name="user", content="use static route")}, next_handler,
    )]
    assert [item["function"]["name"] for item in captured["visible"]] == ["echo"]
    assert captured["decision"].behavior == PermissionBehavior.DENY
    assert api.calls == []
    assert invoker.sent == []


@async_test
async def test_hitl_resume_restores_run_and_invalidates_candidates():
    ctrl, api, invoker = make_controller()
    tools = PolarisAutoDiscoveryTools(ctrl)
    middleware = PolarisAutoDiscoveryMiddleware(ctrl, tools=tools)
    agent = SimpleNamespace(name="coordinator")
    holder = {}

    async def first_handler():
        yield ReplyStartEvent(session_id="s", reply_id="reply-1", name="coordinator")
        chunk = await tools.discover_tool.call(query="billing")
        holder["candidate"] = json.loads(chunk.content[0].text)["candidates"][0]["candidate_id"]
        yield RequireUserConfirmEvent(reply_id="reply-1", tool_calls=[])
        yield ReplyEndEvent(session_id="s", reply_id="reply-1")

    [event async for event in middleware.on_reply(
        agent, {"inputs": UserMsg(name="user", content="refund order")}, first_handler,
    )]
    assert get_auto_discovery_binding() is None
    captured = {}

    async def second_handler():
        schemas = [{"function": {"name": DISCOVER_AGENTS_TOOL_NAME}}]

        async def model_next(**kwargs):
            return kwargs.get("tools", schemas)

        captured["visible"] = await middleware.on_model_call(
            agent, {"tools": schemas}, model_next,
        )
        chunk = await tools.invoke_tool.call(
            candidate_id=holder["candidate"], task="continue refund",
        )
        captured["invoke"] = json.loads(chunk.content[0].text)
        yield ReplyEndEvent(session_id="s", reply_id="reply-1")

    [event async for event in middleware.on_reply(
        agent,
        {"inputs": UserConfirmResultEvent(reply_id="reply-1", confirm_results=[])},
        second_handler,
    )]
    assert [item["function"]["name"] for item in captured["visible"]] == [
        DISCOVER_AGENTS_TOOL_NAME,
    ]
    assert captured["invoke"]["status"] == "candidate_expired"
    assert invoker.sent == []

    # A resume that does not match a pending record disables discovery.
    async def unmatched_handler():
        schemas = [{"function": {"name": DISCOVER_AGENTS_TOOL_NAME}}]

        async def model_next(**kwargs):
            return kwargs.get("tools", schemas)

        captured["hidden"] = await middleware.on_model_call(
            agent, {"tools": schemas}, model_next,
        )
        yield ReplyEndEvent(session_id="s", reply_id="unknown")

    [event async for event in middleware.on_reply(
        agent,
        {"inputs": UserConfirmResultEvent(reply_id="unknown", confirm_results=[])},
        unmatched_handler,
    )]
    assert captured["hidden"] == []
