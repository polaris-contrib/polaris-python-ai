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


"""Call A2A, MCP tools and native RemoteGraph through LangGraph."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, aclosing
from typing import TypedDict

from langchain_core.messages import AIMessage
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from polaris.api.config import init_context_by_config
from polaris.api.log import LogOptions
from polaris.pkg.model.contract import GetServiceContractRequest
from polaris.pkg.model.error import SDKError
from polaris.pkg.model.service import GetHealthyInstancesRequest

from examples._monitoring import (
    NonStreamingResolverView,
    _install_stop_handlers,
    _write_ready,
    build_caller_configuration,
    parser,
)
from examples.agentscope.monitoring.scenario import MCP_PROTOCOL, MCP_VERSION
from examples.langgraph.a2a.consumer.main import build_consumer_graph
from polaris_ai.a2a import AgentCardNotFoundError, HttpClientA2AInvoker, PolarisA2AResolver
from polaris_ai.a2a.auto_discovery import (
    STATUS_COMPLETED,
    STATUS_INVOCATION_FAILED,
    STATUS_REQUEST_REJECTED,
)
from polaris_ai.langgraph import (
    LangGraphEndpointNotFoundError,
    PolarisLangGraphContext,
    PolarisLangGraphMCPClient,
    PolarisLangGraphResolver,
    PolarisRemoteGraph,
)
from polaris_ai.metrics import PolarisCallReporter, close_reporter


class RemoteState(TypedDict, total=False):
    input: str
    output: str


async def wait_for_services(args, polaris, a2a, runs):
    contract_request = GetServiceContractRequest(
        namespace=args.namespace, service=args.mcp_service,
        protocol=MCP_PROTOCOL, version=MCP_VERSION, timeout=3000,
    )
    instance_request = GetHealthyInstancesRequest(
        namespace=args.namespace, service=args.remote_service,
    )
    async with asyncio.timeout(args.timeout_ms / 1000):
        while True:
            try:
                await a2a.async_resolve_card(args.agent_service, caller_key="probe")
                endpoint = await runs.async_resolve(args.remote_service, args.remote_service)
                contract = await polaris.consumer.async_get_service_contract(contract_request)
                if contract is not None:
                    instances = await polaris.consumer.async_get_healthy_instances(instance_request)
                    instance = next((
                        item for item in instances.get_instances()
                        if (item.get_host(), item.get_port()) == (endpoint.host, endpoint.port)
                    ), None)
                    if instance is not None:
                        metadata = instance.get_metadata()
                        if (metadata.get("ai-agent-name") != args.remote_service
                                or {"ai-agent-card", "ai-a2a-version"} & metadata.keys()):
                            raise RuntimeError("Invalid instance metadata for a Runs-only Agent")
                        return
            except (SDKError, AgentCardNotFoundError, LangGraphEndpointNotFoundError):
                pass
            await asyncio.sleep(0.25)


async def run_calls(args, polaris, reporter, stack):
    timeout = args.timeout_ms / 1000
    a2a = PolarisA2AResolver(polaris.context, args.namespace, timeout=args.timeout_ms)
    stack.callback(a2a.close)
    runs = PolarisLangGraphResolver(polaris.context, args.namespace, timeout=args.timeout_ms)
    stack.callback(runs.close)
    await wait_for_services(args, polaris, a2a, runs)
    invoker = HttpClientA2AInvoker(reporter=reporter, timeout_seconds=timeout)
    static = build_consumer_graph(
        NonStreamingResolverView(a2a), args.agent_service, invoker,
    )
    streaming_static = build_consumer_graph(a2a, args.agent_service, invoker)
    mcp = await stack.enter_async_context(PolarisLangGraphMCPClient(
        polaris, args.mcp_service, allow_tools=("search", "lookup"),
        protocol_version=args.protocol_version, reporter=reporter, timeout=timeout,
    ))
    tools = {tool.mcp_name: tool for tool in await mcp.list_tools()}
    tool_node = ToolNode(list(tools.values()), handle_tool_errors=False)
    graph = StateGraph(MessagesState)
    graph.add_node("tools", tool_node)
    graph.add_edge(START, "tools")
    tool_graph = graph.compile()

    async def call_mcp(tool, status="", *, expect_error=False):
        result = await tool_graph.ainvoke({"messages": [AIMessage("", tool_calls=[{
            "name": tools[tool].name, "args": {"status": status}, "id": tool,
        }])]})
        message = result["messages"][-1]
        if (message.status == "error") != expect_error:
            raise RuntimeError(f"Unexpected MCP {tool} result for {status}: {message}")

    remote = PolarisRemoteGraph(runs, args.remote_service, reporter=reporter)
    stack.push_async_callback(remote.aclose)
    calls = {}
    result = await static.ainvoke({"message": "fast"})
    if result["status"] != STATUS_COMPLETED:
        raise RuntimeError(f"Static A2A call failed: {result}")
    calls["agent_send_message"] = result["reply"]
    if args.scenario == "mixed":
        for task, expected in (("slow", STATUS_COMPLETED), ("forbidden", STATUS_REQUEST_REJECTED),
                               ("unavailable", STATUS_INVOCATION_FAILED)):
            result = await static.ainvoke({"message": task})
            if result["status"] != expected:
                raise RuntimeError(f"Unexpected static A2A result for {task}: {result}")
            calls[f"agent_{task}"] = result["status"]

    result = await streaming_static.ainvoke({"message": "fast"})
    if result["status"] != STATUS_COMPLETED:
        raise RuntimeError(f"Streaming A2A call failed: {result}")
    calls["agent_stream"] = result["reply"]

    await call_mcp("search")
    if args.scenario == "success":
        await call_mcp("lookup")
    else:
        await call_mcp("search", "slow")
        await call_mcp("search", "forbidden", expect_error=True)
        await call_mcp("search", "unavailable", expect_error=True)
        await call_mcp("lookup", "tool-error", expect_error=True)
    calls["mcp"] = args.scenario

    graph = StateGraph(RemoteState)
    graph.add_node("remote", remote.ainvoke, input_schema=RemoteState)
    graph.add_edge(START, "remote")
    result = await graph.compile().ainvoke({"input": "invoke"})
    if result.get("output") != f"{args.remote_service}: invoke":
        raise RuntimeError(f"Unexpected Runs invocation result: {result}")
    calls["langgraph_invoke"] = result["output"]
    async with aclosing(remote.astream({"input": "stream"}, stream_mode="values")) as chunks:
        values = [chunk async for chunk in chunks]
    if not values or values[-1].get("output") != f"{args.remote_service}: stream":
        raise RuntimeError(f"Unexpected Runs stream result: {values}")
    calls["langgraph_stream"] = values[-1]["output"]
    return calls


async def main(argv=None):
    arguments = parser()
    arguments.description = __doc__
    arguments.add_argument("--remote-service", required=True)
    args = arguments.parse_args(argv)
    run_dir = args.run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    config = build_caller_configuration(
        polaris_server=args.polaris_server, mode=args.mode, metrics_port=args.metrics_port,
        metrics_interval_ms=args.metrics_interval_ms, pushgateway_address=args.pushgateway_address,
        timeout_ms=args.timeout_ms, run_dir=run_dir,
    )
    sdk = await asyncio.to_thread(
        init_context_by_config, config, log_options=LogOptions(level="info", log_dir=run_dir / "polaris"),
    )
    try:
        with PolarisLangGraphContext(args.namespace, sdk_context=sdk) as polaris:
            reporter = PolarisCallReporter(polaris.consumer, polaris.namespace)
            try:
                async with AsyncExitStack() as stack:
                    calls = await run_calls(args, polaris, reporter, stack)
            finally:
                drained = await close_reporter(reporter, args.report_close_timeout)
        stats = {**reporter.stats(), "drained": drained}
        ready = {
            "mode": args.mode, "scenario": args.scenario, "calls": calls,
            "metrics_port": sdk.get_engine().stat_reporter.port, "report": stats,
        }
        stop = asyncio.Event()
        _install_stop_handlers(stop)
        _write_ready(args.ready_file, ready)
        print("Calls completed", flush=True)
        if args.hold:
            await stop.wait()
    finally:
        await asyncio.to_thread(sdk.destroy)
    if args.mode == "push":
        print("Push flush completed", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
