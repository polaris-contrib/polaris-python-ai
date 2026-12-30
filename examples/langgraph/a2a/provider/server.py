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

"""Expose a compiled StateGraph through the A2A SDK."""

import copy

from a2a.types import AgentInterface, AgentSkill
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, MessagesState, StateGraph

from polaris_ai.a2a import build_agent_card
from polaris_ai.langgraph import create_langgraph_a2a_app
from polaris_ai.langgraph.a2a import GraphExecutor

__all__ = ["GraphExecutor", "create_server"]


def create_server(
    service, url, graph=None, *, version="1.0.0", multi_protocol=False, skills=None,
    card=None, signer=None, invocation_context=None, extended_card=None,
    authorize_extended=None, context_builder=None,
):
    """Create A2A routes matching the interfaces in the public AgentCard."""
    if graph is None:
        def reply(state: MessagesState):
            return {"messages": [AIMessage(content=f"{service}: {state['messages'][-1].text}")]}

        builder = StateGraph(MessagesState)
        builder.add_node("reply", reply)
        builder.add_edge(START, "reply")
        builder.add_edge("reply", END)
        graph = builder.compile(checkpointer=False)
        if skills is None:
            skills = [AgentSkill(id="echo", name="Echo", description="Echo input", tags=["example"])]

    if (extended_card is None) != (authorize_extended is None):
        raise ValueError("An extended card and its authorization hook must be configured together")
    if card is None:
        interfaces = None
        if multi_protocol:
            root = url.rstrip("/")
            interfaces = [
                AgentInterface(
                    url=f"{root}/a2a/v1", protocol_binding="JSONRPC", protocol_version="1.0",
                ),
                AgentInterface(
                    url=f"{root}/a2a/legacy", protocol_binding="JSONRPC", protocol_version="0.3",
                ),
                AgentInterface(
                    url=f"{root}/rest", protocol_binding="HTTP+JSON", protocol_version="1.0",
                ),
            ]
        card = build_agent_card(
            name=service, url=url if interfaces is None else None, interfaces=interfaces,
            description="LangGraph graph exposed as an A2A Agent", version=version,
            streaming=False, skills=() if skills is None else skills,
            extended_agent_card=extended_card is not None,
        )
    else:
        card = copy.deepcopy(card)
        if card.name != service or card.capabilities.extended_agent_card != (extended_card is not None):
            raise ValueError("The supplied AgentCard must match the service and extended card setup")
    if signer is not None:
        card = signer(card)

    app = create_langgraph_a2a_app(
        graph, card, invocation_context=invocation_context, extended_card=extended_card,
        authorize_extended=authorize_extended, context_builder=context_builder,
    )
    return app, card
