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

"""LangGraph tool schemas and the guarded, async ToolNode entry point."""

import json
from typing import Annotated

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import InjectedToolArg, StructuredTool
from langgraph.graph import MessagesState
from langgraph.prebuilt import ToolNode, ToolRuntime
from langgraph.runtime import Runtime
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    InstanceOf,
    PlainSerializer,
    StrictInt,
    StringConstraints,
    ValidationError,
)
from pydantic.json_schema import SkipJsonSchema

from polaris_ai.a2a.auto_discovery import (
    DEFAULT_TOP_K,
    DISCOVER_AGENTS_TOOL_NAME,
    INVOKE_AGENT_TOOL_NAME,
    MAX_QUERY_CHARS,
    MAX_TASK_CHARS,
    MAX_TOP_K,
    REASON_INVALID_REQUEST,
)

from .auto_discovery import TurnContext


class _ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _DiscoverInput(_ToolInput):
    query: Annotated[str, StringConstraints(strict=True, strip_whitespace=True,
                                           min_length=1, max_length=MAX_QUERY_CHARS)]
    top_k: StrictInt = Field(default=DEFAULT_TOP_K, ge=1, le=MAX_TOP_K)


class _InvokeInput(_ToolInput):
    candidate_id: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1)]
    task: Annotated[str, StringConstraints(strict=True, strip_whitespace=True,
                                          min_length=1, max_length=MAX_TASK_CHARS)]


class _RuntimeInput(BaseModel):
    # Older StructuredTool versions use the dump's keys to select arguments.
    # Keep the key there without serializing the trusted runtime object.
    runtime: Annotated[
        SkipJsonSchema[
            Annotated[
                ToolRuntime[TurnContext, MessagesState],
                InstanceOf(),
                PlainSerializer(lambda _: None, return_type=type(None)),
            ]
        ],
        InjectedToolArg,
    ] = Field(repr=False)


class _DiscoverToolInput(_DiscoverInput, _RuntimeInput):
    pass


class _InvokeToolInput(_InvokeInput, _RuntimeInput):
    pass


_MODEL_INPUTS = {
    DISCOVER_AGENTS_TOOL_NAME: _DiscoverInput,
    INVOKE_AGENT_TOOL_NAME: _InvokeInput,
}


def _batch_error(message: AIMessage) -> str:
    if message.invalid_tool_calls or len(message.tool_calls) != 1:
        return "Send exactly one valid A2A tool call per message."
    call = message.tool_calls[0]
    schema = _MODEL_INPUTS.get(call["name"])
    if schema is None or not call.get("id"):
        return "Use one of the registered A2A tools with a tool call ID."
    try:
        schema.model_validate(call["args"])
    except ValidationError:
        return "Check the tool arguments against its schema."
    return ""


def _error_message(name: str, call_id: str, message: str) -> ToolMessage:
    return ToolMessage(
        name=name,
        tool_call_id=call_id,
        content=json.dumps({"reason": REASON_INVALID_REQUEST, "message": message}),
        status="error",
    )


def build_tools(controller, require_run):
    """Use native runtime injection after checking the original model message."""

    def require_call(runtime: ToolRuntime[TurnContext, MessagesState], name: str, **args):
        # Also guard calls made through StructuredTool or a separately built ToolNode.
        state = runtime.state
        messages = state.get("messages", ()) if isinstance(state, dict) else state
        last = messages[-1] if messages else None
        if not isinstance(last, AIMessage):
            raise PermissionError("A2A tools require the original model tool call")
        error = _batch_error(last)
        if error:
            raise PermissionError(error)
        call = last.tool_calls[0]
        if (call["name"] != name or call["id"] != runtime.tool_call_id
                or _MODEL_INPUTS[name].model_validate(call["args"]).model_dump() != args):
            raise PermissionError("A2A tool call does not match the model message")
        return require_run(runtime.context)

    async def discover_agents(query: str, runtime: ToolRuntime[TurnContext, MessagesState],
                              top_k: int = DEFAULT_TOP_K):
        try:
            run = require_call(runtime, DISCOVER_AGENTS_TOOL_NAME, query=query, top_k=top_k)
            result = await controller.discover(run, query, top_k)
            require_run(runtime.context)
        except (PermissionError, RuntimeError) as error:
            return _error_message(DISCOVER_AGENTS_TOOL_NAME, runtime.tool_call_id or "", str(error))
        return json.dumps(result.to_output(), ensure_ascii=False)

    async def invoke_agent(candidate_id: str, task: str,
                           runtime: ToolRuntime[TurnContext, MessagesState]):
        try:
            run = require_call(runtime, INVOKE_AGENT_TOOL_NAME, candidate_id=candidate_id, task=task)
        except (PermissionError, RuntimeError) as error:
            return _error_message(INVOKE_AGENT_TOOL_NAME, runtime.tool_call_id or "", str(error))
        result = await controller.invoke(run, candidate_id, task)
        return json.dumps(result.to_output(), ensure_ascii=False)

    tools = (
        StructuredTool.from_function(
            coroutine=discover_agents,
            args_schema=_DiscoverToolInput,
            description=(
                "Find authorized A2A Agents for a task. Select one candidate_id for invoke_agent. "
                "If the result contains fallback, use its status and result."
            ),
        ),
        StructuredTool.from_function(
            coroutine=invoke_agent,
            args_schema=_InvokeToolInput,
            description="Delegate a task to one Agent selected from the latest discover_agents result.",
        ),
    )
    node = ToolNode(tools)

    async def execute_tools(state: MessagesState, runtime: Runtime[TurnContext]):
        message = state["messages"][-1]
        if not isinstance(message, AIMessage):
            raise ValueError("The A2A tool node requires a model message")
        error = _batch_error(message)
        if not error:
            try:
                require_run(runtime.context)
            except (PermissionError, RuntimeError) as exception:
                error = str(exception)
        if error:
            return {"messages": [
                _error_message(call.get("name") or "", call.get("id") or "", error)
                for call in [*message.tool_calls, *message.invalid_tool_calls]
            ]}
        return await node.ainvoke(state)

    return tools, execute_tools
