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

"""Run a Skill-enabled LangGraph graph with a deterministic model."""

import asyncio
import json

from langchain_core.messages import HumanMessage

from examples.agentscope._common import ai_logging, context, parser
from examples.langgraph._capabilities import build_graph, capability_context
from polaris_ai.langgraph import PolarisLangGraphContext, PolarisLangGraphSkillLoader


async def main(argv=None, *, mounted=False):
    arguments = parser("Read Polaris Skills from a native LangGraph graph")
    source = arguments.add_mutually_exclusive_group(required=mounted)
    source.add_argument("--skill-name", action="append", default=[])
    source.add_argument("--skill-service")
    arguments.add_argument("--skill-version", default="")
    arguments.add_argument("--message", action="append", default=[])
    args = arguments.parse_args(argv)
    if mounted and not args.skill_service:
        arguments.error("--skill-service is required for mounted Skills")
    sdk = context(args, entry=__file__)
    try:
        async with ai_logging(sdk, entry=__file__), PolarisLangGraphContext(
            args.namespace, sdk_context=sdk,
        ) as polaris, PolarisLangGraphSkillLoader(
            polaris, names=args.skill_name, version=args.skill_version,
            service_name=args.skill_service or "",
        ) as loader:
            graph = build_graph("langgraph-skill-agent", loader=loader)
            replies = []
            loaded = []
            for text in args.message or ["/skill-list"]:
                async with capability_context(loader=loader) as turn:
                    loaded = [
                        {"name": skill.resource_name, "version": skill.version}
                        for skill in turn.skill_snapshot.skills
                    ]
                    response = await graph.ainvoke(
                        {"messages": [HumanMessage(content=text)]}, context=turn,
                    )
                    replies.append(response["messages"][-1].text)
            result = {"skills": loaded, "replies": replies}
            print(json.dumps(result, ensure_ascii=False), flush=True)
            return result
    finally:
        await asyncio.to_thread(sdk.destroy)


if __name__ == "__main__":
    asyncio.run(main())
