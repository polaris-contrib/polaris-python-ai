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

"""Resolve a LangGraph endpoint through Polaris and invoke native RemoteGraph."""

import asyncio

from examples.agentscope._common import ai_logging, context, parser
from polaris_ai.langgraph import (
    PolarisLangGraphConfig,
    PolarisLangGraphResolver,
    PolarisRemoteGraph,
)


async def main(argv=None, *, graph_factory=None, reporter=None):
    config = PolarisLangGraphConfig.from_env()
    arguments = parser("Discover and call a LangGraph graph through Polaris")
    arguments.set_defaults(namespace=config.namespace)
    arguments.add_argument("--graph-id", default=config.graph_id)
    arguments.add_argument("--service", default=config.service)
    arguments.add_argument("--message", default="Hello LangGraph")
    args = arguments.parse_args(argv)
    graph_id = args.graph_id or "echo-graph"
    service = args.service or graph_id
    addresses = None
    if args.address is None and args.config is None:
        addresses = config.addresses
    sdk = context(
        args,
        entry=__file__,
        connector_token=config.connector_token or None,
        addresses=addresses,
    )
    try:
        async with ai_logging(sdk, entry=__file__):
            async with PolarisLangGraphResolver(
                sdk,
                args.namespace,
                timeout=config.discovery.timeout,
            ) as resolver:
                async with PolarisRemoteGraph(
                    resolver,
                    graph_id,
                    service=service,
                    graph_factory=graph_factory,
                    api_key=config.api_key,
                    headers=dict(config.headers),
                    reporter=reporter,
                    caller_service=config.caller_service,
                    labels=config.labels,
                ) as graph:
                    result = await graph.ainvoke({"input": args.message})
                    reply = result.get("output") if isinstance(result, dict) else None
                    if not isinstance(reply, str):
                        raise RuntimeError("LangGraph endpoint returned no string output")
                    print(reply, flush=True)
                    return reply
    finally:
        await asyncio.to_thread(sdk.destroy)


if __name__ == "__main__":
    asyncio.run(main())
