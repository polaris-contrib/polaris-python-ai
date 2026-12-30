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

"""Resolve and call a known A2A Agent from a native LangGraph StateGraph."""

import asyncio
import uuid
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from polaris.pkg.model.error import SDKError

from examples.agentscope._common import ai_logging, context, parser
from polaris_ai.a2a import AgentCardNotFoundError, HttpClientA2AInvoker, PolarisA2AResolver
from polaris_ai.a2a.auto_discovery import STATUS_COMPLETED, validate_task
from polaris_ai.a2a.chain import new_chain_context
from polaris_ai.langgraph import PolarisLangGraphConfig
from polaris_ai.metrics import PolarisCallReporter, close_reporter
from polaris_ai.monitoring import stat_reporting_enabled


class ConsumerState(TypedDict):
    message: str
    status: str
    reply: str


def build_consumer_graph(
    resolver,
    service: str,
    invoker,
    *,
    protocol_binding: str = "",
    max_hops: int = 3,
):
    """Build a one-shot LangGraph node that invokes a configured A2A service."""

    async def delegate(state: ConsumerState):
        chain = new_chain_context(uuid.uuid4().hex, max_hops=max_hops)
        try:
            task = validate_task(state["message"])
            resolved = await resolver.async_resolve_card(
                service, protocol_binding=protocol_binding,
            )
        except (AgentCardNotFoundError, SDKError, ValueError) as error:
            raise RuntimeError("configured A2A delegation could not be prepared") from error
        result = await invoker.send_static(resolved, task, chain)
        return {"status": result.status, "reply": result.text}

    builder = StateGraph(ConsumerState)
    builder.add_node("delegate", delegate)
    builder.add_edge(START, "delegate")
    builder.add_edge("delegate", END)
    return builder.compile(checkpointer=False)


async def main(argv=None):
    config = PolarisLangGraphConfig.from_env()
    arguments = parser("Discover and call a known A2A Agent from LangGraph")
    arguments.set_defaults(namespace=config.namespace)
    arguments.add_argument("--service", default="echo-graph-agent")
    arguments.add_argument("--message", default="Hello LangGraph")
    arguments.add_argument(
        "--protocol-binding",
        default="",
        help="Pin JSONRPC or HTTP+JSON; empty selects the first consumable interface",
    )
    arguments.add_argument("--invocation-timeout", type=float, default=30.0)
    args = arguments.parse_args(argv)
    addresses = None
    if args.address is None and args.config is None:
        addresses = config.addresses
    sdk = context(
        args,
        entry=__file__,
        connector_token=config.connector_token or None,
        addresses=addresses,
    )
    resolver = None
    reporter = None
    try:
        resolver = PolarisA2AResolver(sdk, args.namespace)
        async with ai_logging(sdk, entry=__file__):
            if stat_reporting_enabled(sdk):
                reporter = PolarisCallReporter(
                    resolver.consumer, resolver.namespace,
                    caller_service=config.caller_service, labels=config.labels,
                )
            graph = build_consumer_graph(
                resolver,
                args.service,
                HttpClientA2AInvoker(timeout_seconds=args.invocation_timeout, reporter=reporter),
                protocol_binding=args.protocol_binding,
                max_hops=config.a2a_auto_discovery.max_hops,
            )
            result = await graph.ainvoke({"message": args.message})
            if result["status"] != STATUS_COMPLETED:
                raise RuntimeError(
                    f"A2A delegation failed with status {result['status']}: {result['reply']}"
                )
            print(result["reply"], flush=True)
            return result["reply"]
    finally:
        try:
            if resolver is not None:
                resolver.close()
            if reporter is not None:
                await close_reporter(reporter)
        finally:
            await asyncio.to_thread(sdk.destroy)


if __name__ == "__main__":
    asyncio.run(main())
