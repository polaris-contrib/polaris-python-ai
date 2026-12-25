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

"""Serve and register a LangGraph StateGraph as a native A2A Agent."""

import asyncio
import os
import socket
from uuid import uuid4

import uvicorn
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill, Message, Part, Role
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from starlette.applications import Starlette

from examples._support import get_local_host
from examples.agentscope._common import ai_logging, context, parser, server_address
from polaris_ai.a2a import PolarisA2ARegistrar, PolarisA2AServerRegistration


class GraphExecutor(AgentExecutor):
    def __init__(self, graph):
        self.graph = graph

    async def execute(self, context, event_queue):
        result = await self.graph.ainvoke(
            {"messages": [HumanMessage(context.get_user_input())]},
        )
        await event_queue.enqueue_event(Message(
            message_id=uuid4().hex,
            context_id=context.context_id,
            role=Role.ROLE_AGENT,
            parts=[Part(text=str(result["messages"][-1].text))],
        ))

    async def cancel(self, context, event_queue):
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


def create_server(service, url, graph=None):
    if graph is None:
        def reply(state: MessagesState):
            return {"messages": [AIMessage(content=f"{service}: {state['messages'][-1].text}")]}

        builder = StateGraph(MessagesState)
        builder.add_node("reply", reply)
        builder.add_edge(START, "reply")
        builder.add_edge("reply", END)
        graph = builder.compile(checkpointer=False)

    card = AgentCard(
        name=service,
        description="LangGraph echo Agent",
        version="1.0.0",
        capabilities=AgentCapabilities(streaming=False),
        supported_interfaces=[AgentInterface(
            url=url, protocol_binding="JSONRPC", protocol_version="1.0",
        )],
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[AgentSkill(id="echo", name="Echo", description="Echo input", tags=["example"])],
    )
    handler = DefaultRequestHandler(
        agent_executor=GraphExecutor(graph), task_store=InMemoryTaskStore(), agent_card=card,
    )
    return Starlette(routes=[
        *create_agent_card_routes(card),
        *create_jsonrpc_routes(handler, rpc_url="/"),
    ]), card


async def main(argv=None):
    arguments = parser("Register a LangGraph graph as an A2A Agent")
    arguments.add_argument("--service", default="order-status")
    arguments.add_argument("--host")
    arguments.add_argument("--port", type=int, default=8081)
    arguments.add_argument("--ttl", type=int, default=5)
    arguments.add_argument("--registration-port", type=int, default=1)
    arguments.add_argument("--service-token", default=os.getenv("POLARIS_SERVICE_TOKEN", ""))
    args = arguments.parse_args(argv)
    host = args.host or get_local_host(server_address(args))
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.create_server((host, args.port), family=family) as listener:
        port = listener.getsockname()[1]
        endpoint_host = f"[{host}]" if ":" in host else host
        app, card = create_server(args.service, f"http://{endpoint_host}:{port}/")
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
                                raise RuntimeError("A2A server stopped before startup")
                            await asyncio.sleep(0.01)
                    async with PolarisA2AServerRegistration(
                        PolarisA2ARegistrar(
                            sdk, args.namespace, service_token=args.service_token,
                            ttl=args.ttl, registration_port=args.registration_port,
                        ),
                        card,
                    ):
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


if __name__ == "__main__":
    asyncio.run(main())
