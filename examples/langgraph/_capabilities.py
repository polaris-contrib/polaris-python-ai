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

"""Deterministic tool-calling LangGraph example shared by the CLI and A2A Provider."""

from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.runtime import Runtime

from polaris_ai.langgraph import PolarisLangGraphTools


@dataclass(frozen=True)
class CapabilityContext:
    skill_snapshot: object = None
    mcp_tools: tuple = ()


@asynccontextmanager
async def capability_context(loader=None, mcp=None):
    tools = () if mcp is None else tuple(await mcp.list_tools())
    if loader is None:
        yield CapabilityContext(mcp_tools=tools)
    else:
        async with loader.snapshot() as skills:
            yield CapabilityContext(skills, tools)


class DemoModel:
    """Select native tool calls without external model credentials."""

    def __init__(self, service, tools=()):
        self.service = service
        self.tools = tuple(tools)

    def bind_tools(self, tools):
        return DemoModel(self.service, tools)

    async def ainvoke(self, messages):
        task = next(msg.text for msg in reversed(messages) if isinstance(msg, HumanMessage))
        latest = messages[-1]
        echo = next((tool.name for tool in self.tools if tool.name.endswith("__echo_text")), "")
        if isinstance(latest, ToolMessage):
            if latest.status == "success" and latest.name == "read_skill" and echo:
                return self._call(echo, {"text": latest.text})
            return AIMessage(content=latest.text)
        if task == "/skill-list":
            return AIMessage(content="No skills")
        if task.startswith("/skill ") and any(tool.name == "read_skill" for tool in self.tools):
            return self._call("read_skill", {"name": task.removeprefix("/skill ").strip()})
        if echo:
            return self._call(echo, {"text": task})
        return AIMessage(content=f"{self.service}: {task}")

    @staticmethod
    def _call(name, arguments):
        return AIMessage(
            content="", tool_calls=[{"name": name, "args": arguments, "id": uuid4().hex}],
        )


def build_graph(service, *, loader=None, discovery=None, model=None):
    """Compile a graph whose native tools are selected at the start of each turn."""
    graph_tools = PolarisLangGraphTools(() if loader is None else loader.tools, discovery=discovery)
    model = DemoModel(service) if model is None else model
    context_schema = CapabilityContext
    if discovery is not None:
        from polaris_ai.langgraph import TurnContext

        context_schema = TurnContext

    async def call_model(state: MessagesState, runtime: Runtime):
        messages = state["messages"]
        skills = runtime.context.skill_snapshot
        if isinstance(model, DemoModel) and messages[-1].text == "/skill-list":
            names = () if skills is None else (skill.resource_name for skill in skills.skills)
            return {"messages": [AIMessage(content="\n".join(names) or "No skills")]}
        tools = graph_tools.tools(runtime.context)
        bound = model.bind_tools(tools) if tools else model
        prompt = skills.prompt() if skills is not None else ""
        if prompt:
            messages = [SystemMessage(content=prompt), *messages]
        return {"messages": [await bound.ainvoke(messages)]}

    def route(state):
        message = state["messages"][-1]
        return "tools" if message.tool_calls or message.invalid_tool_calls else END

    graph = StateGraph(MessagesState, context_schema=context_schema)
    graph.add_node("model", call_model)
    graph.add_node("tools", graph_tools.tool_node)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", route, ["tools", END])
    graph.add_edge("tools", "model")
    return graph.compile(checkpointer=False)
