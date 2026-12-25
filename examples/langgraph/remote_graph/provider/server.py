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

"""Minimal LangGraph Server-compatible endpoint for the self-contained example."""

import json
from typing import TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route


class GraphState(TypedDict):
    input: str
    output: str


def _sse(event: str, data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


def _message(payload: dict) -> str:
    value = payload.get("input")
    if isinstance(value, dict):
        value = value.get("input", value.get("message"))
    if not isinstance(value, str) or not value.strip():
        raise ValueError("input must contain a non-empty string")
    return value


def create_server(service, graph_id="echo-graph", graph=None):
    """Serve the runs/stream subset used by native ``RemoteGraph``."""
    if graph is None:
        def reply(state: GraphState):
            return {"output": f"{service}: {state['input']}"}

        builder = StateGraph(GraphState)
        builder.add_node("reply", reply)
        builder.add_edge(START, "reply")
        builder.add_edge("reply", END)
        graph = builder.compile(checkpointer=False)

    async def health(_request):
        return JSONResponse({"status": "ok", "service": service, "graph_id": graph_id})

    async def stream_run(request):
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"detail": "request body must be JSON"}, status_code=400)
        assistant_id = payload.get("assistant_id")
        if assistant_id not in (None, "", graph_id):
            return JSONResponse({"detail": "unknown assistant_id"}, status_code=404)
        try:
            message = _message(payload)
        except ValueError as error:
            return JSONResponse({"detail": str(error)}, status_code=400)
        state = await graph.ainvoke({"input": message})
        run_id = uuid4().hex

        async def events():
            yield _sse("metadata", {"run_id": run_id})
            yield _sse("values", state)
            yield _sse("end", {"run_id": run_id, "status": "success"})

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store"},
        )

    return Starlette(routes=[
        Route("/health", health),
        Route("/runs/stream", stream_run, methods=["POST"]),
        Route("/threads/{thread_id}/runs/stream", stream_run, methods=["POST"]),
    ])
