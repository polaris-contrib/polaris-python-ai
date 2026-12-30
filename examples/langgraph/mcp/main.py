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

"""Discover a registered MCP service and print the tools available to a graph."""

import asyncio
import json

from examples.agentscope._common import ai_logging, context, parser
from polaris_ai._mcp import MCPResolver, disabled_contract_tools, mcp_endpoint
from polaris_ai.langgraph import PolarisLangGraphContext, PolarisLangGraphMCPClient


async def main(argv=None):
    arguments = parser("Discover a Polaris MCP service from LangGraph")
    arguments.add_argument("--service", required=True)
    arguments.add_argument("--protocol-version", default="")
    arguments.add_argument("--contract-type", default="")
    arguments.add_argument("--discovery-only", action="store_true",
                           help="Inspect registration and contract without calling the endpoint")
    args = arguments.parse_args(argv)
    sdk = context(args, entry=__file__)
    try:
        async with ai_logging(sdk, entry=__file__), PolarisLangGraphContext(
            args.namespace, sdk_context=sdk,
        ) as polaris:
            if args.discovery_only:
                resolver = MCPResolver(
                    sdk, args.namespace, protocol_version=args.protocol_version,
                    contract_type=args.contract_type,
                )
                instances = await resolver.async_candidates(args.service)
                if not instances:
                    raise LookupError(f"No healthy MCP instance for {args.namespace}/{args.service}")
                instance = instances[0]
                endpoint, _, protocol = mcp_endpoint(instance)
                contract = await resolver.async_get_contract(
                    args.service, protocol=protocol, version=instance.get_version(),
                )
                if contract is None:
                    raise LookupError(f"No MCP contract for {args.namespace}/{args.service}")
                result = {"service": args.service, "instance_id": instance.get_id(),
                          "endpoint": endpoint, "contract_version": contract.version,
                          "disabled_tools": disabled_contract_tools(contract)}
                print(json.dumps(result, ensure_ascii=False), flush=True)
                return result
            async with PolarisLangGraphMCPClient(
                polaris, args.service, protocol_version=args.protocol_version,
                contract_type=args.contract_type,
            ) as mcp:
                tools = await mcp.list_tools()
                result = {
                    "service": args.service,
                    "instance_id": mcp.selected_instance_id,
                    "tools": [tool.name for tool in tools],
                }
                print(json.dumps(result, ensure_ascii=False), flush=True)
                return result
    finally:
        await asyncio.to_thread(sdk.destroy)


if __name__ == "__main__":
    asyncio.run(main())
