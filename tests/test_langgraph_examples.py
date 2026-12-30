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

import asyncio
import json

import httpx

from examples.langgraph.a2a.consumer.main import build_consumer_graph
from examples.langgraph.remote_graph.provider.server import create_server
from polaris_ai.a2a.auto_discovery import STATUS_COMPLETED, InvocationResult


def test_minimal_langgraph_server_streams_values_for_remote_graph():
    async def run():
        app = create_server("echo-langgraph", "echo-graph")
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://example") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json() == {
                "status": "ok",
                "service": "echo-langgraph",
                "graph_id": "echo-graph",
            }
            for path in ("/runs/stream", "/threads/thread-1/runs/stream"):
                response = await client.post(path, json={
                    "assistant_id": "echo-graph",
                    "input": {"input": "Hello RemoteGraph"},
                    "stream_mode": ["values", "updates"],
                })
                assert response.status_code == 200
                assert response.headers["content-type"].startswith("text/event-stream")
                blocks = response.text.strip().split("\n\n")
                assert [block.splitlines()[0] for block in blocks] == [
                    "event: metadata",
                    "event: values",
                    "event: end",
                ]
                data_lines = [block.splitlines()[1] for block in blocks]
                values = json.loads(data_lines[1].removeprefix("data: "))
                assert values == {
                    "input": "Hello RemoteGraph",
                    "output": "echo-langgraph: Hello RemoteGraph",
                }

            wrong_graph = await client.post("/runs/stream", json={
                "assistant_id": "other-graph", "input": {"input": "hello"},
            })
            assert wrong_graph.status_code == 404
            invalid_input = await client.post("/runs/stream", json={
                "assistant_id": "echo-graph", "input": {"input": "  "},
            })
            assert invalid_input.status_code == 400

    asyncio.run(run())


def test_langgraph_a2a_consumer_graph_delegates_known_service():
    async def run():
        calls = []

        class Resolver:
            async def async_resolve_card(self, service, protocol_binding=""):
                calls.append(("resolve", service, protocol_binding))
                return {"service": service}

        class Invoker:
            async def send_static(self, resolved, task, chain):
                calls.append(("send", resolved["service"], task, chain.max_hops))
                return InvocationResult(status=STATUS_COMPLETED, text=f"reply: {task}")

        graph = build_consumer_graph(
            Resolver(),
            "echo-graph-agent",
            Invoker(),
            protocol_binding="JSONRPC",
            max_hops=4,
        )
        result = await graph.ainvoke({"message": "Hello LangGraph"})
        assert result == {
            "message": "Hello LangGraph",
            "status": STATUS_COMPLETED,
            "reply": "reply: Hello LangGraph",
        }
        assert calls == [
            ("resolve", "echo-graph-agent", "JSONRPC"),
            ("send", "echo-graph-agent", "Hello LangGraph", 4),
        ]

    asyncio.run(run())
