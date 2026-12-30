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

"""Run native LangGraph ToolNode against a registered or local MCP echo server."""

import asyncio
import json
import os
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from langchain_core.messages import HumanMessage
from polaris.pkg.model.contract import ServiceContract, ServiceFeature, ServiceFeatureType
from polaris.pkg.model.server import InstanceDeRegisterRequest, InstanceRegisterRequest

from examples._support import get_local_host
from examples.agentscope._common import ai_logging, context, parser, server_address
from examples.langgraph._capabilities import build_graph, capability_context
from examples.langgraph.mcp.agent.server import create_mcp_server
from polaris_ai._async import await_completion
from polaris_ai.langgraph import PolarisLangGraphContext, PolarisLangGraphMCPClient


@asynccontextmanager
async def echo_server(polaris, service, host, *, port=0, token="", ttl=5, transport="streamable-http"):
    """Start and publish the example MCP endpoint and its tool contract."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.create_server((host, port), family=family) as listener:
        port = listener.getsockname()[1]
        mcp_server = create_mcp_server(service)
        if transport == "sse":
            app = mcp_server.sse_app(host=host)
        else:
            app = mcp_server.streamable_http_app(
                streamable_http_path="/mcp", stateless_http=True, host=host,
            )
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        registered = None
        protocol = f"mcp-{transport}"
        version = "1.0.0"

        async def publish():
            nonlocal registered
            registered = await polaris.provider.async_register_instance(
                InstanceRegisterRequest(
                    namespace=polaris.namespace, service=service, service_token=token,
                    host=host, port=port, version=version, protocol=protocol, ttl=ttl,
                    auto_heartbeat=True,
                    metadata={
                        "mcp-server-name": service,
                        "mcp-protocol-version": "2025-06-18",
                        "mcp-endpoint-path": "/sse" if transport == "sse" else "/mcp",
                    },
                ),
            )
            tools = await mcp_server.list_tools()
            await polaris.provider.async_report_service_contract(ServiceContract(
                namespace=polaris.namespace, service=service, protocol=protocol, version=version,
                service_features=[
                    ServiceFeature(
                        type=ServiceFeatureType.MCP_TOOL, name=tool.name,
                        description=tool.description or "",
                        content=tool.model_dump_json(by_alias=True, exclude_none=True),
                    )
                    for tool in tools
                ],
            ))

        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if serving.done():
                        await serving
                        raise RuntimeError("MCP server stopped before startup")
                    await asyncio.sleep(0.01)
            await await_completion(publish())
            yield registered, port, serving
        finally:
            try:
                if registered is not None:
                    await asyncio.to_thread(
                        polaris.provider.deregister_instance,
                        InstanceDeRegisterRequest(
                            namespace=polaris.namespace, service=service, service_token=token,
                            host=host, port=port, instance_id=registered.instance_id,
                        ),
                    )
            finally:
                server.should_exit = True
                await serving


async def invoke_echo(mcp, message):
    graph = build_graph("langgraph-echo")
    async with capability_context(mcp=mcp) as turn:
        response = await graph.ainvoke({"messages": [HumanMessage(content=message)]}, context=turn)
    return response["messages"][-1].text


async def main(argv=None):
    arguments = parser("Call a Polaris MCP tool from a native LangGraph graph")
    arguments.add_argument("--service", default="langgraph-example-mcp")
    arguments.add_argument("--message", default="hello from LangGraph")
    arguments.add_argument("--host")
    arguments.add_argument("--port", type=int, default=0)
    arguments.add_argument("--ttl", type=int, default=5)
    arguments.add_argument("--service-token", default=os.getenv("POLARIS_SERVICE_TOKEN", ""))
    arguments.add_argument("--serve-only", action="store_true")
    arguments.add_argument("--transport", choices=("streamable-http", "sse", "stdio"),
                           default="streamable-http")
    args = arguments.parse_args(argv)
    if args.transport == "stdio":
        if args.serve_only:
            arguments.error("--serve-only requires an HTTP transport")
        async with PolarisLangGraphMCPClient.from_stdio(
            args.service, sys.executable, ["-m", "examples.langgraph.mcp.agent.server"],
            cwd=str(Path(__file__).resolve().parents[4]),
        ) as mcp:
            result = {"reply": await invoke_echo(mcp, args.message), "transport": args.transport}
    else:
        host = args.host or get_local_host(server_address(args))
        sdk = context(args, entry=__file__)
        try:
            async with ai_logging(sdk, entry=__file__), PolarisLangGraphContext(
                args.namespace, sdk_context=sdk,
            ) as polaris:
                async with echo_server(
                    polaris, args.service, host, port=args.port, token=args.service_token,
                    ttl=args.ttl, transport=args.transport,
                ) as (instance, port, serving):
                    if args.serve_only:
                        print(
                            f"Registered {args.namespace}/{args.service} at {host}:{port}",
                            flush=True,
                        )
                        await asyncio.shield(serving)
                        return
                    async with PolarisLangGraphMCPClient(polaris, args.service) as mcp:
                        result = {
                            "reply": await invoke_echo(mcp, args.message), "host": host, "port": port,
                            "transport": args.transport, "instance_id": instance.instance_id,
                        }
        finally:
            await asyncio.to_thread(sdk.destroy)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


if __name__ == "__main__":
    asyncio.run(main())
