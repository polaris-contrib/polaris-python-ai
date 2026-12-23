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

"""Coordinator demo: discover a downstream Agent with Polaris and delegate a task."""

import asyncio
import json
import os
import uuid
from types import SimpleNamespace

from agentscope.credential import CredentialBase
from agentscope.message import TextBlock, ToolCallBlock, ToolResultBlock, UserMsg
from agentscope.model import ChatModelBase, ChatResponse, FinishedReason
from pydantic import BaseModel

from examples.agentscope._common import ai_log_options, context as demo_context, parser, server_address
from polaris_ai.agentscope import (
    PolarisA2AAutoDiscoveryConfig,
    PolarisAgentConfig,
    PolarisAgentRuntime,
    StaticAgentTarget,
)
from polaris_ai.agentscope.config import (
    PolarisA2AConfig,
    PolarisA2ADiscoveryConfig,
    PolarisA2ARegistryConfig,
    PolarisSkillConfig,
)

SYSTEM_PROMPT = (
    "You are a coordinator. Use discover_agents to find a downstream Agent for the "
    "user's task, then call invoke_agent with a candidate_id from that same result."
)


def _last_tool_result(messages):
    for message in reversed(messages):
        if getattr(message, "role", "") == "user":
            return None
        for block in reversed(message.content):
            if isinstance(block, ToolResultBlock):
                return block
    return None


def _user_text(messages):
    for message in reversed(messages):
        if getattr(message, "role", "") == "user":
            return message.get_text_content()
    return ""


def _text_content(block):
    output = block.output
    if isinstance(output, list):
        return "".join(getattr(item, "text", str(item)) for item in output)
    return str(output or "")


class DiscoveryDemoModel(ChatModelBase):
    """Deterministic model driving discover_agents then invoke_agent."""

    class Parameters(BaseModel):
        pass

    def __init__(self):
        super().__init__(
            credential=CredentialBase(),
            model="polaris-auto-discovery-demo",
            parameters=self.Parameters(),
            stream=False,
            max_retries=0,
            retry_delay=0,
        )
        self.formatter = SimpleNamespace(supported_input_media_types=["text"])

    @staticmethod
    def _finish(content):
        return ChatResponse(
            content=[content],
            is_last=True,
            finished_reason=FinishedReason.COMPLETED,
        )

    @staticmethod
    def _tool_names(tools):
        names = set()
        for item in tools or ():
            if isinstance(item, dict):
                name = (item.get("function") or {}).get("name")
            else:
                name = getattr(getattr(item, "function", None), "name", None)
            if name:
                names.add(str(name))
        return names

    async def _call_api(self, model, messages, tools=None, tool_choice=None, **kwargs):
        del model, tool_choice, kwargs
        task = _user_text(messages)
        last_result = _last_tool_result(messages)
        if last_result is None and "discover_agents" not in self._tool_names(tools):
            return self._finish(TextBlock(text=f"static: {task}"))
        if last_result is not None:
            name = getattr(last_result, "name", "")
            try:
                payload = json.loads(_text_content(last_result))
            except (TypeError, ValueError):
                payload = {}
            if name == "discover_agents":
                candidates = payload.get("candidates") or []
                if candidates:
                    return self._finish(ToolCallBlock(
                        id=f"call-{uuid.uuid4().hex}",
                        name="invoke_agent",
                        input=json.dumps({
                            "candidate_id": candidates[0]["candidate_id"],
                            "task": task,
                        }),
                    ))
                if payload.get("fallback"):
                    fallback = payload["fallback"]
                    text = fallback.get("text") or fallback.get("status", "")
                    return self._finish(TextBlock(text=f"fallback: {text}"))
                return self._finish(TextBlock(
                    text=f"no candidate: {payload.get('reason', 'unknown')}",
                ))
            if name == "invoke_agent":
                text = payload.get("text") or payload.get("message") or payload.get("status", "")
                return self._finish(TextBlock(
                    text=f"{payload.get('status', 'unknown')}: {text}",
                ))
        return self._finish(ToolCallBlock(
            id=f"call-{uuid.uuid4().hex}",
            name="discover_agents",
            input=json.dumps({"query": task, "top_k": 5}),
        ))


async def main(argv=None):
    arguments = parser("Discover and invoke a downstream A2A Agent with Polaris")
    arguments.add_argument("--message", default="help me refund order 123")
    arguments.add_argument("--max-hops", type=int, default=3)
    arguments.add_argument("--max-candidates", type=int, default=10)
    arguments.add_argument(
        "--static-service",
        default="",
        help="Treat tasks containing this text as already matched by a static target",
    )
    arguments.add_argument(
        "--fallback-service",
        default="",
        help="Static fallback Agent used once when the catalog is temporarily unavailable",
    )
    args = arguments.parse_args(argv)
    config = PolarisAgentConfig(
        namespace=args.namespace,
        addresses=(server_address(args),),
        connector_token=os.environ.get("POLARIS_AI_CONNECTOR_TOKEN", os.environ.get("POLARIS_TOKEN", "")),
        service_token=os.environ.get("POLARIS_AI_SERVICE_TOKEN", os.environ.get("POLARIS_SERVICE_TOKEN", "")),
        skill=PolarisSkillConfig(enabled=False),
        a2a=PolarisA2AConfig(
            registry=PolarisA2ARegistryConfig(enabled=False),
            discovery=PolarisA2ADiscoveryConfig(enabled=False),
            auto_discovery=PolarisA2AAutoDiscoveryConfig(
                enabled=True,
                max_candidates=args.max_candidates,
                max_hops=args.max_hops,
            ),
        ),
    )
    sdk = demo_context(args, entry=__file__)
    try:
        async with PolarisAgentRuntime(
            config, sdk_context=sdk, ai_log_options=ai_log_options(__file__),
        ) as runtime:
            controller = runtime.create_auto_discovery(
                static_target_matcher=(
                    (lambda task: args.static_service in task)
                    if args.static_service else None
                ),
                static_fallback=(
                    (lambda task: StaticAgentTarget(
                        config.namespace, args.fallback_service,
                    ))
                    if args.fallback_service else None
                ),
                protocol_binding="JSONRPC",
            )
            agent = runtime.create_agent(
                name="coordinator",
                system_prompt=SYSTEM_PROMPT,
                model=DiscoveryDemoModel(),
                auto_discovery=controller,
            )
            reply = await agent.reply(UserMsg(name="user", content=args.message))
            print(reply.get_text_content(), flush=True)
            return reply.get_text_content()
    finally:
        await asyncio.to_thread(sdk.destroy)


if __name__ == "__main__":
    asyncio.run(main())
