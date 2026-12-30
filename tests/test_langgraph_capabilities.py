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
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import httpx
import httpx2
import pytest
from a2a.client import ClientConfig, ClientFactory
from a2a.types import AgentSkill, GetExtendedAgentCardRequest
from a2a.utils.signing import create_agent_card_signer, create_signature_verifier
from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph import END, START, MessagesState, StateGraph
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from polaris.pkg.model.error import ErrorCode, SDKError
from polaris.pkg.model.server import InstanceRegisterResponse
from polaris.pkg.model.skill import SkillDownloadResponse

from examples.langgraph._capabilities import build_graph
from polaris_ai.a2a import PolarisA2ARegistrar, PolarisA2AServerRegistration, build_agent_card
from polaris_ai.a2a._card import prepare_agent_card
from polaris_ai.langgraph import (
    PolarisLangGraphContext,
    PolarisLangGraphMCPClient,
    PolarisLangGraphSkillLoader,
    PolarisLangGraphTools,
    PolarisSkillSnapshot,
    create_langgraph_a2a_app,
)
from tests._support import FakeContext, FakeEngine, skill_zip, snapshot
from tests.test_a2a_auto_discovery import async_test
from tests.test_mcp import FakeConsumer, FakeReporter, disabled_contract, instance


def tool_call(name, arguments, call_id="call"):
    return {"type": "tool_call", "name": name, "id": call_id, "args": arguments}


def test_agent_card_builder_uses_resource_names_as_polaris_skill_ids():
    polaris_skill = SimpleNamespace(resource_name="weather", name="Weather", description="Forecast")
    application_skill = AgentSkill(id="echo", name="Echo", description="Echo input")
    options = {"name": "agent", "url": "http://127.0.0.1:8080/"}
    card = build_agent_card(**options, skills=[application_skill, polaris_skill])
    assert [skill.id for skill in card.skills] == ["echo", "weather"]
    with pytest.raises(ValueError, match="Duplicate AgentCard Skill ID"):
        build_agent_card(**options, skills=[application_skill, application_skill])


@async_test
async def test_mcp_native_tool_preserves_schema_result_and_checks_current_contract(monkeypatch):
    calls = []
    transport_calls = []
    entered = asyncio.Event()
    resume = asyncio.Event()
    consumer = FakeConsumer([instance(port=8080)])
    reporter = FakeReporter()
    schema = {
        "type": "object",
        "properties": {
            "config": {"type": "array", "items": {"type": "integer"}},
            "run_manager": {"type": "string"},
        },
        "required": ["config", "run_manager"],
        "additionalProperties": False,
    }
    args = {"config": [1, 2], "run_manager": "preserve this field"}

    async def app(request):
        payload = json.loads(request.content)
        method = payload["method"]
        transport_calls.append((request.url.port, method))
        if method == "server/discover":
            response = {
                "error": {"code": -32601, "message": "Method not found"},
            }
        elif method == "initialize":
            response = {"result": {
                "protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                "serverInfo": {"name": "test", "version": "1"},
            }}
        elif method == "notifications/initialized":
            return httpx2.Response(202)
        elif method == "tools/list":
            description = "Echo" if request.url.port != 8081 else "Incompatible"
            definition = Tool(
                name="echo", description=description, input_schema=schema,
                annotations=ToolAnnotations(read_only_hint=True),
            )
            response = {"result": {"tools": [definition.model_dump(by_alias=True)]}}
        else:
            calls.append((request.url.port, payload["params"]["arguments"]))
            if request.url.port == 8080:
                entered.set()
                await resume.wait()
            if request.url.port == 8083:
                return httpx2.Response(503)
            response = {"result": CallToolResult(
                content=[TextContent(type="text", text="OK")],
                structured_content={"sum": 3},
            ).model_dump(by_alias=True)}
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], **response})

    from polaris_ai._mcp_observation import ToolCallObservingTransport

    monkeypatch.setattr("polaris_ai._mcp.ConsumerAPI", lambda _: consumer)
    monkeypatch.setattr(
        "polaris_ai.langgraph.mcp._observed_http_client",
        lambda **kwargs: httpx2.AsyncClient(
            transport=ToolCallObservingTransport(httpx2.MockTransport(app)), **kwargs,
        ),
    )
    sdk = FakeContext(FakeEngine())
    async with PolarisLangGraphContext(sdk_context=sdk) as polaris:
        async with PolarisLangGraphMCPClient(
            polaris, "search-mcp", contract_type="mcp", reporter=reporter,
        ) as mcp:
            (tool,) = await mcp.list_tools()
            assert convert_to_openai_tool(tool)["function"]["parameters"] == schema
            tasks = PolarisLangGraphTools([tool])
            graph = StateGraph(MessagesState)
            graph.add_node("tools", tasks.tool_node)
            graph.add_edge(START, "tools")
            graph.add_edge("tools", END)
            compiled = graph.compile(checkpointer=False)

            async def execute(arguments):
                message = AIMessage(content="", tool_calls=[tool_call(tool.name, arguments)])
                result = await compiled.ainvoke({"messages": [message]})
                return result["messages"][-1]

            bad_input = await execute({"config": "bad"})
            assert bad_input.status == "error" and not calls
            first = asyncio.create_task(execute(args))
            await asyncio.wait_for(entered.wait(), 2)
            consumer.instances = [instance(port=8081), instance(port=8082)]
            await mcp.refresh()
            second = await execute(args)
            assert second.artifact["structuredContent"] == {"sum": 3}
            assert second.tool_call_id == "call"
            resume.set()
            assert (await first).content == "OK"
            assert mcp.selected_instance_id.endswith(":8082")
            assert calls == [(8080, args), (8082, args)]
            assert {(report["port"], report["http_status"]) for report in reporter.calls} == {
                (8080, 200), (8082, 200),
            }
            assert all(report["called_instance"].get_port() == report["port"]
                       for report in reporter.calls)
            assert all(request.type == "mcp" for request in consumer.contract_calls)
            consumer.contract = disabled_contract("echo")
            assert await mcp.list_tools() == []
            assert (await execute(args)).status == "error"
            consumer.contract = RuntimeError("contract unavailable")
            assert (await execute(args)).status == "error"
            assert len(calls) == 2
            consumer.contract = None
            consumer.instances = [instance(port=8083), instance(port=8084)]
            await mcp.refresh()
            assert (await execute(args)).status == "error"
            assert calls[-1] == (8083, args)
            assert (await execute(args)).content == "OK"
            assert calls[-1] == (8084, args)
            assert any(report["port"] == 8083 and report["http_status"] == 503
                       for report in reporter.calls)
    assert consumer.watches[0].closed and not sdk.is_destroy()


@async_test
async def test_mcp_idle_recycler_retries_an_unwatch_failure(monkeypatch):
    unwatch_calls = []
    recycled = asyncio.Event()

    class Consumer(FakeConsumer):
        async def async_unwatch_service(self, watch):
            unwatch_calls.append(watch)
            if len(unwatch_calls) == 1:
                raise RuntimeError("transient unwatch failure")
            await super().async_unwatch_service(watch)
            recycled.set()

    consumer = Consumer([instance()])
    monkeypatch.setattr("polaris_ai._mcp.ConsumerAPI", lambda _: consumer)
    async with PolarisLangGraphContext(sdk_context=FakeContext(FakeEngine())) as polaris:
        async with PolarisLangGraphMCPClient(
            polaris, "search-mcp", filter_contract=False, idle_timeout=0.01,
        ) as client:
            await asyncio.wait_for(recycled.wait(), 2)
            assert unwatch_calls == [consumer.watches[0]] * 2
            assert client._pool.clients == ()
            assert not client._idle_task.done()
        assert client._idle_task.done()


@async_test
async def test_mounted_skill_snapshot_keeps_its_version_and_assets_until_turn_finishes():
    engine = FakeEngine()
    sdk = FakeContext(engine)
    for version in ("v1", "v2"):
        engine.downloads[("weather", version)] = SkillDownloadResponse(
            code=0, version=version, content_type="application/zip",
            data=skill_zip(extra=("reference.txt", version)),
        )
    engine.snapshot = snapshot(mounts=[("default:weather", "v1", "weather")])
    async with PolarisLangGraphContext(sdk_context=sdk) as polaris:
        loader = PolarisLangGraphSkillLoader(polaris, service_name="weather-agent",
                                             refresh_interval=0)
        tools = PolarisLangGraphTools(loader.tools)
        graph = StateGraph(MessagesState, context_schema=PolarisSkillSnapshot)
        graph.add_node("tools", tools.tool_node)
        graph.add_edge(START, "tools")
        graph.add_edge("tools", END)
        compiled = graph.compile(checkpointer=False)

        async def read(turn, relative_path):
            message = AIMessage(content="", tool_calls=[
                tool_call("read_skill_resource", {"name": "weather", "relative_path": relative_path}),
            ])
            result = await compiled.ainvoke({"messages": [message]}, context=turn)
            return result["messages"][-1]

        async with loader.snapshot() as first:
            directory = Path(first.get("weather").dir)
            engine.snapshot = snapshot(mounts=[("default:weather", "v2", "weather")])
            async with loader.snapshot() as second:
                assert second.get("weather").version == "v2"
                assert (await read(second, "reference.txt")).content == "v2"
                assert (await read(first, "reference.txt")).content == "v1"
                assert (await read(first, "../reference.txt")).status == "error"
            engine.snapshot = snapshot()
            async with loader.snapshot() as empty:
                assert empty.skills == ()
                assert (await read(empty, "reference.txt")).status == "error"
            engine.snapshot = snapshot(mounts=[("default:weather", "v2", "weather")])
            async with loader.snapshot() as remounted:
                assert remounted.get("weather").version == "v2"
            closing = asyncio.create_task(loader.async_close())
            await asyncio.sleep(0)
            assert not closing.done() and directory.exists()
        await closing
        assert loader._latest.skills == ()
        assert not directory.exists()
    assert not sdk.is_destroy()
    assert all(method == "download_skill" for method, _ in engine.skill_calls)


@async_test
async def test_explicit_card_update_waits_for_visibility_and_preserves_signature(monkeypatch):
    class StableEngine(FakeEngine):
        def sync_register(self, request):
            self.register_calls.append(request)
            return InstanceRegisterResponse("same-instance")

    engine = StableEngine()
    sdk = FakeContext(engine)
    visible = None

    async def discover(_self, _request):
        if visible is None:
            return None
        item = SimpleNamespace(
            get_id=lambda: "same-instance",
            get_version=lambda: engine.register_calls[-1].version,
            get_metadata=lambda: visible,
        )
        return SimpleNamespace(get_instances=lambda: [item])

    monkeypatch.setattr("polaris_ai.a2a.server.AgentDiscoveryAPI.async_discover_agent_instances", discover)
    initial = build_agent_card(name="agent", url="http://127.0.0.1:8080/", streaming=False)
    registrar = PolarisA2ARegistrar(sdk)
    async with PolarisA2AServerRegistration(registrar, initial) as registration:
        updated = await registration.card_modifier(None)
        updated.version = "2.0.0"
        updated.skills.append(AgentSkill(id="weather", name="Weather", description="Forecast"))
        key = b"test-only-local-agent-card-signing-key-123"
        signer = create_agent_card_signer(key, {"alg": "HS256"})
        verify = create_signature_verifier(lambda *_: key, ["HS256"])
        updated = signer(updated)
        pending = await registration.async_update_card(updated, verify_timeout=0.01)
        assert pending.status == "visibility_pending"
        assert not (await registration.card_modifier(None)).skills
        assert await registration.async_update_card(updated, verify_timeout=0.01) == pending
        assert len(engine.register_calls) == 2
        visible = engine.register_calls[-1].metadata
        published = await registration.async_update_card(updated, verify_timeout=0.1)
        assert published.status == "visible" and published.instance_id == "same-instance"
        assert len(engine.register_calls) == 2
        confirmed = await registration.card_modifier(None)
        verify(prepare_agent_card(visible["ai-agent-card"]).card)
        verify(confirmed)
        assert confirmed.version == engine.register_calls[-1].version == "2.0.0"
        confirmed.supported_interfaces[0].url = "http://127.0.0.1:8081/"
        with pytest.raises(ValueError, match="same service"):
            await registration.async_update_card(confirmed)
    assert [request.instance_id for request in engine.deregister_calls] == ["same-instance"]


@async_test
async def test_unacknowledged_card_write_keeps_public_snapshot_and_blocks_further_writes():
    engine = FakeEngine()
    initial = build_agent_card(name="agent", url="http://127.0.0.1:8080/", streaming=False)
    registrar = PolarisA2ARegistrar(FakeContext(engine))
    async with PolarisA2AServerRegistration(registrar, initial) as registration:
        def unacknowledged(request):
            engine.register_calls.append(request)
            raise SDKError(ErrorCode.ErrCodeUnknownResult, "timed out", result_unknown=True)

        registrar._provider.register_instance = unacknowledged
        updated = await registration.card_modifier(None)
        updated.description = "An update"
        outcome = await registration.async_update_card(updated)
        assert outcome.status == "outcome_unknown"
        assert await registration.card_modifier(None) == initial
        assert await registration.async_update_card(updated) == outcome
        assert len(engine.register_calls) == 2
    assert [request.instance_id for request in engine.deregister_calls] == ["id-1"]


@pytest.mark.parametrize("rollback_succeeds", [False, True])
@async_test
async def test_cancelled_card_update_checks_rollback_outcome(monkeypatch, rollback_succeeds):
    entered = Event()
    release = Event()

    class BlockingEngine(FakeEngine):
        def sync_register(self, request):
            self.register_calls.append(request)
            if len(self.register_calls) == 2:
                entered.set()
                assert release.wait(5)
            if len(self.register_calls) == 3 and not rollback_succeeds:
                raise SDKError(ErrorCode.ErrCodeUnknownResult, "timed out", result_unknown=True)
            self.visible = request
            return InstanceRegisterResponse("same-instance")

    engine = BlockingEngine()

    async def discover(_self, _request):
        item = SimpleNamespace(
            get_id=lambda: "same-instance",
            get_version=lambda: engine.visible.version,
            get_metadata=lambda: engine.visible.metadata,
        )
        return SimpleNamespace(get_instances=lambda: [item])

    monkeypatch.setattr("polaris_ai.a2a.server.AgentDiscoveryAPI.async_discover_agent_instances", discover)
    initial = build_agent_card(name="agent", url="http://127.0.0.1:8080/", streaming=False)
    registrar = PolarisA2ARegistrar(FakeContext(engine))
    async with PolarisA2AServerRegistration(registrar, initial) as registration:
        updated = await registration.card_modifier(None)
        updated.description = "An update"
        updating = asyncio.create_task(registration.async_update_card(updated))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            updating.cancel()
            await asyncio.sleep(0)
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await updating
        assert await registration.card_modifier(None) == initial
        assert len(engine.register_calls) == 3

        result = await registration.async_update_card(updated, verify_timeout=0.1)
        if rollback_succeeds:
            assert result.status == "visible"
            assert len(engine.register_calls) == 4
        else:
            assert result.status == "outcome_unknown"
            assert len(engine.register_calls) == 3


@async_test
async def test_authenticated_extended_card_uses_optional_authorization_hook():
    public = build_agent_card(
        name="agent", url="http://127.0.0.1:8080/", streaming=False,
        extended_agent_card=True,
        skills=[AgentSkill(id="echo", name="Echo", description="Echo")],
    )
    extended = build_agent_card(
        name="agent", url="http://127.0.0.1:8080/", streaming=False,
        skills=[AgentSkill(id="private", name="Private", description="Private Skill")],
    )

    async def authorize(context):
        return context.state["headers"].get("authorization") == "Bearer permitted-test-caller"

    app = create_langgraph_a2a_app(
        build_graph("agent"), public, extended_card=extended, authorize_extended=authorize,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://127.0.0.1:8080") as http:
        card = (await http.get("/.well-known/agent-card.json")).json()
        assert [skill["id"] for skill in card["skills"]] == ["echo"]
        request = {"jsonrpc": "2.0", "id": "1", "method": "GetExtendedAgentCard", "params": {}}
        for headers in ({}, {"Authorization": "Bearer unapproved"}):
            response = (await http.post("/", json=request, headers=headers)).json()
            assert "error" in response and "Private Skill" not in str(response)
        http.headers["Authorization"] = "Bearer permitted-test-caller"
        client = ClientFactory(ClientConfig(httpx_client=http)).create(public)
        card = await client.get_extended_agent_card(GetExtendedAgentCardRequest())
        assert [skill.id for skill in card.skills] == ["private"]


@pytest.mark.parametrize("protocol", ["mcp-streamable-http", "mcp-sse"])
@pytest.mark.parametrize(("status", "http_status"), [("forbidden", 403), ("unavailable", 503)])
@async_test
async def test_mcp_monitoring_observes_http_and_sse_post_status(
    monkeypatch, protocol, status, http_status,
):
    import asyncio
    import socket

    import uvicorn
    from polaris.pkg.model.service import RetStatus

    from examples.agentscope.monitoring.scenario import (
        ScenarioMCPMiddleware,
        create_scenario_mcp_app,
        create_scenario_mcp_server,
    )

    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        consumer = FakeConsumer([instance(port=port, protocol=protocol)])
        monkeypatch.setattr("polaris_ai._mcp.ConsumerAPI", lambda _: consumer)
        reporter = FakeReporter()
        fixture = create_scenario_mcp_server("search-mcp")
        if protocol == "mcp-sse":
            app = fixture.sse_app()
            app.add_middleware(ScenarioMCPMiddleware)
        else:
            app = create_scenario_mcp_app(fixture, host="127.0.0.1")
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if serving.done():
                        await serving
                        pytest.fail("MCP fixture did not start")
                    await asyncio.sleep(0.01)
            async with PolarisLangGraphContext(sdk_context=FakeContext(FakeEngine())) as polaris:
                async with PolarisLangGraphMCPClient(
                    polaris, "search-mcp", allow_tools=("search", "lookup"),
                    reporter=reporter, timeout=2,
                ) as client:
                    assert await client.list_tools()
                    assert reporter.calls == []
                    replies = await asyncio.gather(
                        client.call_tool("search", {"status": "fast"}),
                        client.call_tool("search", {"status": "slow"}),
                    )
                    assert all(not reply.is_error for reply in replies)
                    result = await client.call_tool("lookup", {"status": "tool-error"})
                    assert result.is_error
                    (connection,) = client._pool.clients
                    with pytest.raises(Exception):
                        await client.call_tool("search", {"status": status})
                    if http_status == 403 and protocol == "mcp-streamable-http":
                        assert client._pool.clients == (connection,)
                    if http_status == 503:
                        assert client._pool.clients == ()
                    result = await client.call_tool("search", {"status": "fast"})
                    assert not result.is_error
                    if http_status == 403 and protocol == "mcp-streamable-http":
                        assert client._pool.clients == (connection,)
            assert len(reporter.calls) == 5
            ok_code = 202 if protocol == "mcp-sse" else 200
            assert [(row["tool_name"], row["http_status"]) for row in reporter.calls] == [
                ("search", ok_code), ("search", ok_code), ("lookup", ok_code), ("search", http_status),
                ("search", ok_code),
            ]
            assert [row["ret_status"] for row in reporter.calls[:3]] == [
                RetStatus.RetSuccess, RetStatus.RetSuccess, RetStatus.RetFail,
            ]
            assert reporter.calls[2]["ret_code"] == -1
            assert reporter.calls[3]["ret_code"] == http_status
            assert all(row["port"] == port for row in reporter.calls)
        finally:
            server.should_exit = True
            await serving
