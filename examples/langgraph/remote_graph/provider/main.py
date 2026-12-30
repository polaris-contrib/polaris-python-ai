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

"""Serve a local LangGraph graph endpoint and register it in Polaris."""

import asyncio
import os
import socket

import uvicorn

from examples._support import get_local_host
from examples.agentscope._common import ai_logging, context, parser, server_address
from examples.langgraph.remote_graph.provider.server import create_server
from polaris_ai.langgraph import LangGraphTransport, PolarisLangGraphRegistrar


async def main(argv=None):
    arguments = parser("Register a local LangGraph graph endpoint")
    arguments.add_argument("--service", default="echo-langgraph")
    arguments.add_argument("--graph-id", default="echo-graph")
    arguments.add_argument("--host")
    arguments.add_argument("--port", type=int, default=8123)
    arguments.add_argument("--ttl", type=int, default=5)
    arguments.add_argument("--version", default="1.0.0")
    arguments.add_argument("--service-token", default=os.getenv("POLARIS_SERVICE_TOKEN", ""))
    args = arguments.parse_args(argv)
    host = args.host or get_local_host(server_address(args))
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.create_server((host, args.port), family=family) as listener:
        port = listener.getsockname()[1]
        app = create_server(args.service, args.graph_id)
        sdk = context(args, entry=__file__, component=f"provider-{args.service}")
        try:
            async with ai_logging(sdk, entry=__file__):
                server = uvicorn.Server(uvicorn.Config(app, log_level="info"))
                serving = asyncio.create_task(server.serve(sockets=[listener]))
                try:
                    async with asyncio.timeout(10):
                        while not server.started:
                            if serving.done():
                                await serving
                                raise RuntimeError("LangGraph endpoint stopped before startup")
                            await asyncio.sleep(0.01)
                    async with PolarisLangGraphRegistrar(
                        sdk,
                        args.namespace,
                        service_token=args.service_token,
                        ttl=args.ttl,
                    ) as registrar:
                        await registrar.async_register(
                            args.service,
                            [LangGraphTransport(
                                host,
                                port,
                                "/",
                                graph_id=args.graph_id,
                            )],
                            version=args.version,
                        )
                        print(
                            f"Registered {args.namespace}/{args.service} "
                            f"graph={args.graph_id} at {host}:{port}",
                            flush=True,
                        )
                        await asyncio.shield(serving)
                finally:
                    server.should_exit = True
                    await serving
        finally:
            await asyncio.to_thread(sdk.destroy)


if __name__ == "__main__":
    asyncio.run(main())
