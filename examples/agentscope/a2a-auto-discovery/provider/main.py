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

"""Run one echo Agent that auto discovery can find in Polaris."""

import asyncio
import os
import socket

import uvicorn
from agentscope.message import AssistantMsg

from examples._support import get_local_host
from examples.agentscope._common import ai_logging, context, parser, server_address
from examples.agentscope.a2a.provider.server import create_server
from polaris_ai.agentscope import PolarisA2ARegistrar, PolarisA2AServerRegistration


class EchoAgent:
    """Model-free downstream Agent returning a distinguishable reply."""

    def __init__(self, service: str):
        self.service = service

    async def reply(self, message):
        text = message.get_text_content()
        return AssistantMsg(name=self.service, content=f"{self.service}: {text}")


async def main(argv=None):
    arguments = parser("Register an echo A2A Agent for auto discovery")
    arguments.add_argument("--service", default="billing-refunds")
    arguments.add_argument("--host")
    arguments.add_argument("--port", type=int, default=8080)
    arguments.add_argument("--ttl", type=int, default=5)
    arguments.add_argument("--registration-port", type=int, default=1)
    arguments.add_argument("--version", default="1.0.0")
    arguments.add_argument(
        "--service-token", default=os.environ.get("POLARIS_SERVICE_TOKEN", ""),
    )
    args = arguments.parse_args(argv)
    args.host = args.host or get_local_host(server_address(args))
    family = socket.AF_INET6 if ":" in args.host else socket.AF_INET
    listener = socket.create_server((args.host, args.port), family=family)
    sdk = None
    serving = None
    server = None
    try:
        port = listener.getsockname()[1]
        endpoint_host = f"[{args.host}]" if ":" in args.host else args.host
        sdk = context(args, entry=__file__, component=f"provider-{args.service}")
        async with ai_logging(sdk, entry=__file__):
            app, card = create_server(
                args.service,
                f"http://{endpoint_host}:{port}/",
                agent=EchoAgent(args.service),
                version=args.version,
            )
            server = uvicorn.Server(uvicorn.Config(app, log_level="info"))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            async with asyncio.timeout(10):
                while not server.started:
                    if serving.done():
                        await serving
                        raise RuntimeError("A2A server stopped before startup")
                    await asyncio.sleep(0.01)
            async with PolarisA2AServerRegistration(
                PolarisA2ARegistrar(
                    sdk,
                    args.namespace,
                    service_token=args.service_token,
                    ttl=args.ttl,
                    registration_port=args.registration_port,
                ),
                card,
            ):
                print(
                    f"Registered {args.namespace}/{args.service} at {args.host}:{port}",
                    flush=True,
                )
                await asyncio.shield(serving)
    finally:
        try:
            if serving is not None:
                server.should_exit = True
                await serving
        finally:
            listener.close()
            if sdk is not None:
                await asyncio.to_thread(sdk.destroy)


if __name__ == "__main__":
    asyncio.run(main())
