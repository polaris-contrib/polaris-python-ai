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

"""Expose a compiled LangGraph graph as an A2A HTTP application."""

from __future__ import annotations

import copy
import inspect
from urllib.parse import urlsplit
from uuid import uuid4

try:
    from a2a.server.agent_execution import AgentExecutor
    from a2a.server.request_handlers import DefaultRequestHandler
    from a2a.server.routes import (
        create_agent_card_routes,
        create_jsonrpc_routes,
        create_rest_routes,
    )
    from a2a.server.routes.common import DefaultServerCallContextBuilder
    from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
    from a2a.types import Message, Part, Role
    from a2a.utils.errors import InvalidRequestError
    from langchain_core.messages import HumanMessage
    from starlette.applications import Starlette
except ImportError as error:
    raise ImportError(
        "LangGraph A2A serving requires polaris-python-ai[langgraph,a2a] and a2a-sdk[http-server]."
    ) from error


class GraphExecutor(AgentExecutor):
    """Forward inbound A2A text to a compiled LangGraph graph."""

    def __init__(self, graph, invocation_context=None):
        self.graph = graph
        self.invocation_context = invocation_context

    async def execute(self, context, event_queue):
        inputs = {"messages": [HumanMessage(context.get_user_input())]}
        if self.invocation_context is None:
            result = await self.graph.ainvoke(inputs)
        else:
            async with self.invocation_context(context) as turn:
                result = await self.graph.ainvoke(inputs, context=turn)
        await event_queue.enqueue_event(Message(
            message_id=uuid4().hex,
            context_id=context.context_id,
            role=Role.ROLE_AGENT,
            parts=[Part(text=str(result["messages"][-1].text))],
        ))

    async def cancel(self, context, event_queue):
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


def create_langgraph_a2a_app(
    graph, card, *, invocation_context=None, extended_card=None, authorize_extended=None,
    context_builder=None,
):
    """Serve the configured card's HTTP interfaces and invoke the graph on each request.

    Use an async context manager factory as `invocation_context` to provide
    trusted per-request graph context. `authorize_extended` receives the A2A
    ServerCallContext and must explicitly allow access to the separate card.
    Attach an active PolarisA2AServerRegistration as `app.state.registration`
    to serve its latest confirmed public snapshot.
    """
    card = copy.deepcopy(card)
    if card.capabilities.streaming or card.capabilities.push_notifications:
        raise ValueError("This GraphExecutor serves non-streaming requests without push notifications")
    if authorize_extended is not None and not callable(authorize_extended):
        raise TypeError("authorize_extended must be callable")
    if (extended_card is None) != (authorize_extended is None):
        raise ValueError("Supply an extended card together with its authorization hook")
    if card.capabilities.extended_agent_card != (extended_card is not None):
        raise ValueError("The public AgentCard must describe the configured extended-card endpoint")

    async def authorize(card, call_context):
        allowed = authorize_extended(call_context)
        if inspect.isawaitable(allowed):
            allowed = await allowed
        if allowed is not True:
            raise InvalidRequestError(message="Access to the extended AgentCard is denied")
        return copy.deepcopy(card)

    handler = DefaultRequestHandler(
        agent_executor=GraphExecutor(graph, invocation_context), task_store=InMemoryTaskStore(),
        agent_card=card, extended_agent_card=copy.deepcopy(extended_card),
        extended_card_modifier=authorize if extended_card is not None else None,
    )

    async def public_card(initial):
        registration = getattr(app.state, "registration", None)
        if registration is None:
            return initial
        return await registration.card_modifier(initial)

    routes = create_agent_card_routes(card, card_modifier=public_card)
    if context_builder is None:
        context_builder = DefaultServerCallContextBuilder()
    if not card.supported_interfaces:
        raise ValueError("At least one A2A interface is required")
    jsonrpc = {}
    rest = set()
    for interface in card.supported_interfaces:
        path = urlsplit(interface.url).path
        version = interface.protocol_version
        if interface.protocol_binding == "JSONRPC" and version in ("", "0.3", "0.3.0", "1.0", "1.0.0"):
            path = path or "/"
            jsonrpc[path] = jsonrpc.get(path, False) or version in ("0.3", "0.3.0")
        elif interface.protocol_binding == "HTTP+JSON" and version in ("", "1.0", "1.0.0"):
            rest.add(path.rstrip("/"))
        else:
            raise ValueError(f"Unsupported GraphExecutor interface {interface.protocol_binding}/{version}")
    for path, legacy in jsonrpc.items():
        routes.extend(create_jsonrpc_routes(
            handler, rpc_url=path, context_builder=context_builder, enable_v0_3_compat=legacy,
        ))
    for path in sorted(rest):
        routes.extend(create_rest_routes(handler, path_prefix=path, context_builder=context_builder))
    app = Starlette(routes=routes)
    return app
