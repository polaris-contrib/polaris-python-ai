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

"""Route native LangGraph tools alongside Polaris A2A tools."""

from langgraph.prebuilt import ToolNode


def _unique_tools(tools):
    by_name = {}
    for tool in tools:
        if tool.name in by_name:
            raise ValueError(f"Duplicate LangGraph tool name {tool.name!r}")
        by_name[tool.name] = tool
    return tuple(by_name.values())


class PolarisLangGraphTools:
    """Bind and execute the same per-invocation MCP and application tools.

    The invocation context can carry `mcp_tools`. If discovery is supplied,
    pass its original TurnContext so the A2A node can validate the whole batch.
    """

    def __init__(self, tools=(), *, discovery=None):
        self._tools = tuple(tools)
        self._discovery = discovery
        self._a2a_tools = () if discovery is None else discovery.tools
        self._a2a_names = frozenset(tool.name for tool in self._a2a_tools)
        _unique_tools((*self._tools, *self._a2a_tools))

    def tools(self, context):
        return _unique_tools((
            *self._tools, *getattr(context, "mcp_tools", ()), *self._a2a_tools,
        ))

    def _tool_error(self, error: LookupError | OSError | ValueError) -> str:
        return str(error)

    async def tool_node(self, state, runtime):
        message = state["messages"][-1]
        if self._a2a_names.intersection(
            call.get("name") for call in (*message.tool_calls, *message.invalid_tool_calls)
        ):
            return await self._discovery.tool_node(state, runtime)
        tools = self.tools(runtime.context)
        return await ToolNode(
            tools, handle_tool_errors=self._tool_error,
        ).ainvoke(state)
