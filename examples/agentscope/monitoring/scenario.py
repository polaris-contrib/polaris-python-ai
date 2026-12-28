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

"""Deterministic A2A and MCP endpoints used by the monitoring verification."""

from __future__ import annotations

import asyncio
import json

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from examples._monitoring import MCP_PROTOCOL_VERSION as MCP_PROTOCOL_VERSION
from examples.agentscope.a2a.provider.server import create_server

FAST_DELAY_SECONDS = 0.020
SLOW_DELAY_SECONDS = 0.120
ERROR_DELAY_SECONDS = 0.040

MCP_PROTOCOL = "mcp-streamable-http"
MCP_VERSION = "1.0.0"
MCP_ENDPOINT_PATH = "/mcp"


def _json_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _json_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _json_strings(item)


def a2a_scenario_from_body(body: bytes) -> str:
    """Return the deterministic A2A behavior selected by a request body."""
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        text = body.decode("utf-8", errors="ignore").lower()
    else:
        text = " ".join(_json_strings(payload)).lower()
    if "forbidden" in text:
        return "forbidden"
    if "unavailable" in text:
        return "unavailable"
    if "slow" in text:
        return "slow"
    return "fast"


def _jsonrpc_calls(payload):
    items = payload if isinstance(payload, list) else [payload]
    for item in items:
        if isinstance(item, dict) and item.get("method") == "tools/call":
            yield item


def mcp_scenario_from_body(body: bytes) -> str:
    """Return the deterministic MCP behavior selected by a tools/call body."""
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "other"
    for call in _jsonrpc_calls(payload):
        params = call.get("params")
        if not isinstance(params, dict):
            continue
        arguments = params.get("arguments")
        status = arguments.get("status") if isinstance(arguments, dict) else ""
        if status in ("forbidden", "unavailable", "slow", "tool-error"):
            return status
        return "fast"
    return "other"


def _send_text(status: int, text: str):
    body = json.dumps({"error": text}).encode("utf-8")

    async def send_response(send):
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": body})

    return send_response


async def _buffer_post_body(receive):
    chunks = []
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        if message["type"] != "http.request":
            continue
        chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            return b"".join(chunks)


class ScenarioA2AMiddleware:
    """Inject deterministic A2A failures and latency before the real server."""

    def __init__(
        self,
        app,
        *,
        fast_delay: float = FAST_DELAY_SECONDS,
        slow_delay: float = SLOW_DELAY_SECONDS,
        error_delay: float = ERROR_DELAY_SECONDS,
    ):
        self.app = app
        self.fast_delay = fast_delay
        self.slow_delay = slow_delay
        self.error_delay = error_delay

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return
        body = await _buffer_post_body(receive)
        if body is None:
            return
        scenario = a2a_scenario_from_body(body)
        if scenario == "forbidden":
            await asyncio.sleep(self.error_delay)
            await _send_text(403, "forbidden")(send)
            return
        if scenario == "unavailable":
            await asyncio.sleep(self.error_delay)
            await _send_text(503, "unavailable")(send)
            return
        await asyncio.sleep(self.slow_delay if scenario == "slow" else self.fast_delay)
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class ScenarioMCPMiddleware:
    """Inject deterministic MCP tools/call failures and latency."""

    def __init__(
        self,
        app,
        *,
        fast_delay: float = FAST_DELAY_SECONDS,
        slow_delay: float = SLOW_DELAY_SECONDS,
        error_delay: float = ERROR_DELAY_SECONDS,
    ):
        self.app = app
        self.fast_delay = fast_delay
        self.slow_delay = slow_delay
        self.error_delay = error_delay

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return
        body = await _buffer_post_body(receive)
        if body is None:
            return
        scenario = mcp_scenario_from_body(body)
        if scenario == "forbidden":
            await asyncio.sleep(self.error_delay)
            await _send_text(403, "forbidden")(send)
            return
        if scenario == "unavailable":
            await asyncio.sleep(self.error_delay)
            await _send_text(503, "unavailable")(send)
            return
        if scenario != "other":
            delay = {
                "slow": self.slow_delay,
                "tool-error": self.error_delay,
                "fast": self.fast_delay,
            }[scenario]
            await asyncio.sleep(delay)
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def create_scenario_a2a_app(
    service: str,
    base_url: str,
    *,
    version: str = "1.0.0",
    fast_delay: float = FAST_DELAY_SECONDS,
    slow_delay: float = SLOW_DELAY_SECONDS,
    error_delay: float = ERROR_DELAY_SECONDS,
):
    """Build the official A2A server with deterministic transport behavior."""
    app, card = create_server(service, base_url, version=version)
    app.add_middleware(
        ScenarioA2AMiddleware,
        fast_delay=fast_delay,
        slow_delay=slow_delay,
        error_delay=error_delay,
    )
    return app, card


def create_scenario_mcp_server(service: str) -> MCPServer:
    """Create an MCP server exposing the deterministic scenario Tools."""
    server = MCPServer(
        service,
        title="Polaris monitoring scenario MCP Server",
        instructions="Deterministic monitoring verification server.",
    )

    @server.tool(description="Deterministic search Tool")
    async def search(status: str = "") -> str:
        return "search"

    @server.tool(description="Deterministic lookup Tool")
    async def lookup(status: str = "") -> str:
        if status == "tool-error":
            raise ToolError("tool failed")
        return "lookup"

    return server


def create_scenario_mcp_app(
    server: MCPServer,
    *,
    host: str,
    fast_delay: float = FAST_DELAY_SECONDS,
    slow_delay: float = SLOW_DELAY_SECONDS,
    error_delay: float = ERROR_DELAY_SECONDS,
):
    """Build the official MCP HTTP app with deterministic transport behavior."""
    app = server.streamable_http_app(
        streamable_http_path=MCP_ENDPOINT_PATH,
        stateless_http=True,
        host=host,
    )
    app.add_middleware(
        ScenarioMCPMiddleware,
        fast_delay=fast_delay,
        slow_delay=slow_delay,
        error_delay=error_delay,
    )
    return app
