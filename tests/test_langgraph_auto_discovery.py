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
import json
from contextlib import aclosing
from dataclasses import replace
from importlib import import_module
from unittest.mock import Mock

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from polaris.pkg.config.api import Configuration
from polaris.pkg.model.agent_discovery import agent_discovery_cache_scope
from polaris.pkg.model.error import ErrorCode, SDKError
from pydantic import ValidationError

from polaris_ai.a2a import A2AChainContext, StaticAgentTarget, chain_context
from polaris_ai.langgraph import (
    PolarisLangGraphA2AAutoDiscoveryConfig,
    PolarisLangGraphAutoDiscovery,
    PolarisLangGraphConfig,
    PolarisLangGraphContext,
    TurnContext,
)
from tests._support import FakeContext, FakeEngine
from tests.test_a2a_auto_discovery import (
    FakeDiscoveryAPI,
    async_test,
    instance_message,
    instances_response,
    snapshot,
)

coordinator = import_module("examples.langgraph.a2a-auto-discovery.coordinator.main")
provider = import_module("examples.langgraph.a2a-auto-discovery.provider.main")
MESSAGE = "get help with billing refunds and order status"
CONFIG = PolarisLangGraphConfig(
    connector_token="different-from-sdk-token",
    a2a_auto_discovery=PolarisLangGraphA2AAutoDiscoveryConfig(enabled=True),
)


@pytest.fixture
def discovery_context(monkeypatch):
    sdk = FakeContext(FakeEngine())
    config = Configuration()
    config.set_default()
    connector = config.get_global().get_server_connector()
    connector.token = "sdk-token"
    connector.addresses = ["example.test:8091"]
    sdk.get_config = lambda: config
    core = FakeDiscoveryAPI(snapshots=[snapshot(
        ("billing-refunds", {"ai-agent-card-url": "https://catalog.example.test/card"}),
        ("order-status", {}),
    )])
    core.close = Mock()
    factory = Mock(return_value=core)
    monkeypatch.setattr("polaris.api.agent_discovery.create_agent_discovery_by_context", factory)
    with PolarisLangGraphContext("ns", sdk_context=sdk) as polaris:
        yield polaris, core, factory, connector
    assert not sdk.is_destroy()


@pytest.fixture
def transport(monkeypatch):
    app, _ = provider.create_server("billing-refunds", "http://127.0.0.1:8080/")
    requests = []

    async def recording_app(scope, receive, send):
        requests.append((scope["method"], scope["path"], dict(scope["headers"])))
        await app(scope, receive, send)

    monkeypatch.setattr(
        "polaris_ai.a2a.auto_discovery.httpx.AsyncHTTPTransport",
        lambda: httpx.ASGITransport(app=recording_app),
    )
    return requests


def call(name, call_id, **args):
    return {"name": name, "id": call_id, "args": args, "type": "tool_call"}


def tool_graph(node):
    graph = StateGraph(MessagesState, context_schema=TurnContext)
    graph.add_node("tools", node)
    graph.add_edge(START, "tools")
    return graph.compile(checkpointer=False)


async def run_tools(graph, turn, *calls, invalid=()):
    result = await graph.ainvoke({"messages": [
        AIMessage(content="", tool_calls=list(calls), invalid_tool_calls=list(invalid)),
    ]}, context=turn)
    return [item for item in result["messages"] if isinstance(item, ToolMessage)]


def test_config_and_disabled_ownership(discovery_context):
    polaris, core, factory, _ = discovery_context
    prefix = "POLARIS_AI_LANGGRAPH_A2A_AUTO_DISCOVERY_"
    default = PolarisLangGraphConfig.from_env({})
    assert default.a2a_auto_discovery == PolarisLangGraphA2AAutoDiscoveryConfig(False, 10, 3)
    config = PolarisLangGraphConfig.from_env({
        prefix + "ENABLED": "yes", prefix + "MAX_CANDIDATES": "2", prefix + "MAX_HOPS": "5",
    })
    assert config.a2a_auto_discovery == PolarisLangGraphA2AAutoDiscoveryConfig(True, 2, 5)
    with pytest.raises(ValueError, match="max_candidates"):
        PolarisLangGraphConfig.from_env({prefix + "MAX_CANDIDATES": "11"})
    with pytest.raises(ValueError, match="max_hops"):
        PolarisLangGraphA2AAutoDiscoveryConfig(max_hops=True)
    for disabled in (default, replace(config, enabled=False)):
        with PolarisLangGraphAutoDiscovery(polaris, disabled) as discovery:
            assert discovery.tools == () and discovery.tool_node is None
            with discovery.turn(MESSAGE) as turn:
                assert turn.run is None
    factory.assert_not_called()
    core.close.assert_not_called()


@async_test
async def test_graph_selects_one_candidate_and_summarizes_with_unbound_model(
    discovery_context, transport,
):
    polaris, core, factory, connector = discovery_context

    def observe(names):
        assert set(names) == {"billing-refunds", "order-status"}
        assert core.calls == [("catalog", "ns")]
        assert transport == []

    summaries = []

    class SummarizingModel(coordinator.DiscoveryDemoModel):
        async def ainvoke(self, messages):
            assert isinstance(messages[-1], ToolMessage) and messages[-1].name == "invoke_agent"
            summaries.append(json.loads(messages[-1].content))
            return await super().ainvoke(messages)

    model = SummarizingModel(preferred_service="billing-refunds", observe_candidates=observe)
    with PolarisLangGraphAutoDiscovery(polaris, CONFIG, protocol_binding="JSONRPC") as discovery:
        factory.assert_called_once_with(polaris.context)
        schemas = [convert_to_openai_tool(tool)["function"]["parameters"]
                   for tool in discovery.tools]
        assert [set(schema["properties"]) for schema in schemas] == [
            {"query", "top_k"}, {"candidate_id", "task"},
        ]
        assert schemas[0]["properties"]["top_k"]["default"] == 5
        graph = coordinator.build_coordinator_graph(model, discovery, None)
        assert graph.checkpointer is False
        assert "task" in graph.get_context_jsonschema()["properties"]
        with discovery.turn(MESSAGE, principal="caller", tenant="tenant", caller_key="stable") as turn:
            assert turn.run.credential_key() == (
                agent_discovery_cache_scope(
                    connector.get_token(), connector.get_protocol(), connector.get_addresses(),
                ),
                "caller", "tenant",
            )
            assert turn.run.caller_key == "stable"
            result = await graph.ainvoke({"messages": [HumanMessage(MESSAGE)]}, context=turn)
        assert turn.run.closed
    core.close.assert_called_once()
    assert not polaris.context.is_destroy()
    assert result == {"reply": f"completed: billing-refunds: {MESSAGE}"}
    assert len(summaries) == 1 and summaries[0]["status"] == "completed"
    assert core.calls == [("catalog", "ns"), ("instances", "ns", "billing-refunds")]
    assert len(transport) == 1 and transport[0][:2] == ("POST", "/")
    assert transport[0][2][b"x-polaris-agent-chain-id"] == turn.chain.chain_id.encode()
    assert transport[0][2][b"x-polaris-agent-hop-count"] == b"1"


@async_test
async def test_whole_batch_and_raw_arguments_are_rejected_before_dispatch(discovery_context):
    polaris, core, _, _ = discovery_context
    with PolarisLangGraphAutoDiscovery(polaris, CONFIG) as discovery:
        graph = tool_graph(discovery.tool_node)
        search = call("discover_agents", "s", query=MESSAGE)
        batches = [
            [search, call("invoke_agent", "i", candidate_id="opaque", task=MESSAGE)],
            [call("invoke_agent", key, candidate_id="opaque", task=MESSAGE) for key in ("i", "i2")],
            [search, call("discover_agents", "s2", query=MESSAGE)],
            [search, call("other_tool", "o")],
            [call("discover_agents", "s", query=MESSAGE, runtime={"context": "forged"})],
            [call("discover_agents", "s", query=MESSAGE, top_k=True)],
            [call("discover_agents", "s", query=MESSAGE, top_k=0)],
            [call("discover_agents", "s", query="  ")],
            [call("invoke_agent", "i", candidate_id="c", task=MESSAGE, address="elsewhere")],
        ]
        with discovery.turn(MESSAGE) as turn:
            for batch in batches:
                results = await run_tools(graph, turn, *batch)
                assert [item.tool_call_id for item in results] == [item["id"] for item in batch]
                assert all(item.status == "error" for item in results)
            [_, invalid] = await run_tools(graph, turn, search, invalid=[
                {"name": "invoke_agent", "args": "{", "id": "malformed", "error": "json"},
            ])
            assert invalid.tool_call_id == "malformed" and invalid.status == "error"
            native = tool_graph(ToolNode(discovery.tools))
            [rejected] = await run_tools(
                native, turn, call("discover_agents", "s", query=MESSAGE, runtime={"fake": "ctx"}),
            )
            assert rejected.status == "error"
            with pytest.raises(ValidationError):
                await discovery.tools[0].ainvoke(search)
        with discovery.turn(MESSAGE, static_target=StaticAgentTarget("ns", "billing-refunds")) as turn:
            assert turn.run is None
            [rejected] = await run_tools(graph, turn, search)
            assert rejected.status == "error"
        assert core.calls == []


@async_test
async def test_composed_tool_node_routes_native_and_a2a_calls(discovery_context, transport):
    from langchain_core.tools import tool

    from polaris_ai.langgraph import PolarisLangGraphTools

    polaris, core, _, _ = discovery_context
    calls = []

    @tool
    async def local_echo(text: str) -> str:
        """Echo accepted local tool input."""
        calls.append(text)
        return text

    with PolarisLangGraphAutoDiscovery(polaris, CONFIG) as discovery:
        tools = PolarisLangGraphTools(discovery=discovery)
        graph = tool_graph(tools.tool_node)
        with discovery.turn(MESSAGE, mcp_tools=(local_echo,)) as turn:
            responses = await run_tools(
                graph, turn, call("discover_agents", "catalog", query=MESSAGE),
                call("local_echo", "local", text="mixed"),
            )
            assert [msg.status for msg in responses] == ["error", "error"]
            assert calls == [] and not core.calls
            responses = await run_tools(graph, turn, call("local_echo", "local", text="ok"))
            assert responses[-1].content == "ok"
            [candidates] = await run_tools(graph, turn, call("discover_agents", "search", query=MESSAGE))
            candidate = next(
                row for row in json.loads(candidates.content)["candidates"]
                if row["name"] == "billing-refunds"
            )
            [reply] = await run_tools(
                graph, turn,
                call("invoke_agent", "delegate", candidate_id=candidate["candidate_id"], task=MESSAGE),
            )
            assert json.loads(reply.content)["status"] == "completed"
        assert calls == ["ok"]
        assert core.calls == [("catalog", "ns"), ("instances", "ns", "billing-refunds")]
        assert len(transport) == 1


@async_test
async def test_candidate_isolation_refresh_and_closure(discovery_context, transport):
    polaris, core, _, _ = discovery_context
    with PolarisLangGraphAutoDiscovery(polaris, CONFIG) as discovery:
        graph = tool_graph(discovery.tool_node)
        search = call("discover_agents", "s", query=MESSAGE)

        async def turn_id(turn):
            [result] = await run_tools(graph, turn, search)
            return json.loads(result.content)["candidates"][0]["candidate_id"]

        with discovery.turn(MESSAGE) as first, discovery.turn(MESSAGE) as second:
            first_id, second_id = await asyncio.gather(turn_id(first), turn_id(second))
            previous_id = await turn_id(first)
            assert len({first_id, second_id, previous_id}) == 3
            for stale in (first_id, second_id):
                [result] = await run_tools(
                    graph, first, call("invoke_agent", "i", candidate_id=stale, task=MESSAGE),
                )
                assert json.loads(result.content)["status"] == "candidate_expired"
            with PolarisLangGraphAutoDiscovery(polaris, CONFIG) as other:
                [result] = await run_tools(tool_graph(other.tool_node), first, search)
                assert result.status == "error"
            assert first.run.active
        assert first.run.closed and second.run.closed
        assert first.run.pool.lookup(previous_id) == (None, None)
        [result] = await run_tools(graph, first, search)
        assert result.status == "error"
        assert core.calls == [("catalog", "ns")] * 3
        assert transport == []


@pytest.mark.parametrize("changed", ["scope", "identity"])
@async_test
async def test_identity_change_during_instance_revalidation_blocks_send(
    discovery_context, transport, changed,
):
    polaris, core, _, connector = discovery_context
    identity = ("caller", "tenant")
    instance_lookup = core.async_discover_agent_instances

    async def change_binding(request):
        nonlocal identity
        if changed == "scope":
            connector.token = "replacement-token"
        else:
            identity = ("other", "tenant")
        return await instance_lookup(request)

    core.async_discover_agent_instances = change_binding
    with PolarisLangGraphAutoDiscovery(polaris, CONFIG) as discovery:
        graph = tool_graph(discovery.tool_node)
        with discovery.turn(MESSAGE, principal="caller", tenant="tenant",
                            identity_provider=lambda: identity) as turn:
            [result] = await run_tools(graph, turn, call("discover_agents", "s", query=MESSAGE))
            candidate = json.loads(result.content)["candidates"][0]["candidate_id"]
            [result] = await run_tools(
                graph, turn, call("invoke_agent", "i", candidate_id=candidate, task=MESSAGE),
            )
            assert json.loads(result.content)["status"] == "candidate_unauthorized"
            assert turn.run.closed and turn.run.pool.lookup(candidate) == (None, None)
    assert transport == []


@pytest.mark.parametrize("stop", ["full_stream", "early_stream", "cancel"])
@async_test
async def test_stream_and_cancellation_release_candidates(discovery_context, transport, stop):
    polaris, core, _, _ = discovery_context
    with PolarisLangGraphAutoDiscovery(polaris, CONFIG) as discovery:
        graph = tool_graph(discovery.tool_node)
        task_started = asyncio.Event()

        async def wait_on_catalog(request):
            task_started.set()
            await asyncio.Future()

        state = {"messages": [AIMessage(content="", tool_calls=[
            call("discover_agents", "s", query=MESSAGE),
        ])]}

        if stop == "cancel":
            core.async_get_agent_services = wait_on_catalog
            turns = []

            async def execute():
                with discovery.turn(MESSAGE) as turn:
                    turns.append(turn)
                    await graph.ainvoke(state, context=turn)

            pending = asyncio.create_task(execute())
            await asyncio.wait_for(task_started.wait(), timeout=2)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert turns[0].run.closed
            return

        with discovery.turn(MESSAGE) as turn:
            candidate = ""
            async with aclosing(graph.astream(state, context=turn, stream_mode="values")) as events:
                async for event in events:
                    if isinstance(last := event["messages"][-1], ToolMessage):
                        candidate = json.loads(last.content)["candidates"][0]["candidate_id"]
                    if stop == "early_stream" and candidate:
                        break
            assert candidate and turn.run.pool.lookup(candidate)[0] is not None
        assert turn.run.closed and turn.run.pool.lookup(candidate) == (None, None)
        assert transport == []


@async_test
async def test_graph_uses_inbound_hops_and_terminal_fallback(discovery_context, transport):
    from tests.test_mcp import FakeReporter

    polaris, core, _, _ = discovery_context
    fallback = Mock(return_value=StaticAgentTarget("ns", "billing-refunds"))
    reporter = FakeReporter()
    reporter.close = Mock()
    async with PolarisLangGraphAutoDiscovery(
        polaris, CONFIG, static_fallback=fallback, reporter=reporter,
    ) as discovery:
        graph = coordinator.build_coordinator_graph(coordinator.DiscoveryDemoModel(), discovery, None)
        with chain_context(A2AChainContext("inbound", 3, 5)):
            with discovery.turn(MESSAGE) as turn:
                result = await graph.ainvoke({"messages": [HumanMessage(MESSAGE)]}, context=turn)
        assert result["reply"].startswith("hop_limit_exceeded:")
        assert core.calls == [("catalog", "ns")] and transport == []
        assert reporter.calls == []
        fallback.assert_not_called()

        core.snapshots[:] = [SDKError(ErrorCode.ErrCodeNetworkError, "catalog unavailable")]
        core.instances[:] = [instances_response(instances=[instance_message()])]
        with discovery.turn(MESSAGE) as turn:
            result = await graph.ainvoke({"messages": [HumanMessage(MESSAGE)]}, context=turn)
        fallback.assert_called_once_with(MESSAGE)
        assert result == {"reply": f"fallback: billing-refunds: {MESSAGE}"}
        assert core.calls[-2:] == [("catalog", "ns"), ("instances", "ns", "billing-refunds")]
        assert len(transport) == len(reporter.calls) == 1
        assert reporter.calls[0]["service"] == "billing-refunds"
        assert reporter.calls[0]["method"] == "SendMessage"
        assert reporter.calls[0]["http_status"] == 200
    reporter.close.assert_not_called()
