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

"""Serve and register a native LangGraph graph as an A2A Agent."""

import asyncio
import os
import socket
from contextlib import AsyncExitStack, asynccontextmanager

import uvicorn
from a2a.types import AgentSkill

from examples._support import get_local_host
from examples.agentscope._common import ai_logging, context, parser, server_address
from examples.langgraph._capabilities import build_graph, capability_context
from examples.langgraph.a2a.provider.server import create_server
from polaris_ai.a2a import PolarisA2ARegistrar, PolarisA2AServerRegistration, listener_url
from polaris_ai.langgraph import PolarisLangGraphContext


async def run(
    argv=None,
    *,
    default_service="echo-graph-agent",
    default_skill_source="none",
    default_skill_refresh_interval=30.0,
    entry=None,
    server_factory=None,
    on_ready=None,
):
    """Run one LangGraph-backed A2A Provider with configurable defaults."""
    entry = entry or __file__
    arguments = parser("Register a LangGraph graph as an A2A Agent")
    arguments.add_argument("--service", default=default_service)
    arguments.add_argument("--host")
    arguments.add_argument("--port", type=int, default=8082)
    arguments.add_argument("--ttl", type=int, default=5)
    arguments.add_argument("--registration-port", type=int, default=1)
    arguments.add_argument("--agent-version", default="1.0.0")
    arguments.add_argument("--service-token", default=os.getenv("POLARIS_SERVICE_TOKEN", ""))
    arguments.add_argument("--multi-protocol", action="store_true")
    arguments.add_argument(
        "--skill-source",
        choices=("none", "published", "mounted"),
        default=default_skill_source,
    )
    arguments.add_argument("--skill-name", action="append", default=[])
    arguments.add_argument("--skill-version", default="")
    arguments.add_argument("--skill-service")
    arguments.add_argument(
        "--skill-refresh-interval", type=float, default=default_skill_refresh_interval,
    )
    arguments.add_argument("--mcp-service")
    arguments.add_argument("--mcp-contract-type", default="")
    args = arguments.parse_args(argv)
    if args.skill_source == "mounted" and args.skill_name:
        arguments.error("Use --skill-service for mounted Skills")
    host = args.host or get_local_host(server_address(args))
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.create_server((host, args.port), family=family) as listener:
        port = listener.getsockname()[1]
        url = listener_url(host, port)
        sdk = context(args, entry=entry, component=f"provider-{args.service}")
        try:
            async with ai_logging(sdk, entry=entry), AsyncExitStack() as stack:
                polaris = await stack.enter_async_context(
                    PolarisLangGraphContext(args.namespace, sdk_context=sdk),
                )
                loader = None
                mcp = None
                if args.skill_source != "none":
                    from polaris_ai.langgraph import PolarisLangGraphSkillLoader

                    mount = ""
                    if args.skill_source == "mounted":
                        mount = args.skill_service or args.service
                    loader = await stack.enter_async_context(PolarisLangGraphSkillLoader(
                        polaris, names=args.skill_name, version=args.skill_version,
                        service_name=mount, refresh_interval=args.skill_refresh_interval,
                    ))
                if args.mcp_service:
                    from polaris_ai.langgraph import PolarisLangGraphMCPClient

                    mcp = await stack.enter_async_context(PolarisLangGraphMCPClient(
                        polaris, args.mcp_service, contract_type=args.mcp_contract_type,
                    ))

                @asynccontextmanager
                async def invocation_context(_request):
                    async with capability_context(loader, mcp) as turn:
                        yield turn

                options = {"version": args.agent_version}
                if args.multi_protocol:
                    options["multi_protocol"] = True
                if loader is not None or mcp is not None:
                    options["graph"] = build_graph(args.service, loader=loader)
                    options["invocation_context"] = invocation_context
                    async with capability_context(loader) as initial:
                        options["skills"] = public_skills(initial.skill_snapshot)
                factory = server_factory or create_server
                app, card = factory(args.service, url, **options)
                registration = PolarisA2AServerRegistration(
                    PolarisA2ARegistrar(
                        sdk, args.namespace, service_token=args.service_token,
                        ttl=args.ttl, registration_port=args.registration_port,
                    ),
                    card,
                )
                if hasattr(app, "state"):
                    app.state.registration = registration
                server = uvicorn.Server(uvicorn.Config(app, log_level="info"))
                serving = asyncio.create_task(server.serve(sockets=[listener]))
                try:
                    async with asyncio.timeout(10):
                        while not server.started:
                            if serving.done():
                                await serving
                                raise RuntimeError("A2A server stopped before startup")
                            await asyncio.sleep(0.01)
                    async with registration:
                        if on_ready is not None:
                            on_ready(registration, loader)
                        print(
                            f"Registered {args.namespace}/{args.service} at {host}:{port}",
                            flush=True,
                        )
                        await asyncio.shield(serving)
                finally:
                    server.should_exit = True
                    await serving
        finally:
            await asyncio.to_thread(sdk.destroy)


def public_skills(snapshot):
    """Project the Skills loaded by this provider into public A2A skills."""
    if snapshot is None:
        return []
    return [
        AgentSkill(
            id=skill.resource_name, name=skill.name, description=skill.description,
            tags=["polaris"],
        )
        for skill in snapshot.skills
    ]


async def main(argv=None):
    return await run(argv, default_service="echo-graph-agent", entry=__file__)


if __name__ == "__main__":
    asyncio.run(main())
