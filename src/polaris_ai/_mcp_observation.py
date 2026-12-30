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

"""Observe actual MCP tools/call HTTP requests without modifying the MCP SDK."""

from __future__ import annotations

import contextvars
import json
import time

import httpx2

_mcp_observation = contextvars.ContextVar(
    "polaris_mcp_call_observation", default=None,
)


class MCPCallObservation:
    """Per logical Tool call state filled by the HTTP transport wrapper."""

    __slots__ = ("tool_name", "http_status", "started_ns")

    def __init__(self, tool_name: str):
        self.tool_name = tool_name
        self.http_status = 0
        self.started_ns = time.monotonic_ns()


def bind_mcp_observation(observation):
    return _mcp_observation.set(observation)


def reset_mcp_observation(token):
    _mcp_observation.reset(token)


def current_mcp_observation():
    return _mcp_observation.get()


def rpc_method_from_request(request) -> str:
    """Return the JSON-RPC method of a POST request body, or an empty string."""
    if request.method != "POST":
        return ""
    try:
        content = request.content
    except Exception:
        return ""
    if not content:
        return ""
    try:
        payload = json.loads(content)
    except (TypeError, ValueError, UnicodeDecodeError):
        return ""
    if isinstance(payload, dict):
        method = payload.get("method")
        return method if isinstance(method, str) else ""
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict) and isinstance(item.get("method"), str):
                return item["method"]
    return ""


class ToolCallObservingTransport(httpx2.AsyncBaseTransport):
    """Record the HTTP status of actual ``tools/call`` POST attempts."""

    def __init__(self, inner=None):
        self._inner = inner if inner is not None else httpx2.AsyncHTTPTransport()

    async def handle_async_request(self, request):
        observation = _mcp_observation.get()
        observe = (observation is not None
                   and rpc_method_from_request(request) == "tools/call")
        if not observe:
            return await self._inner.handle_async_request(request)
        try:
            response = await self._inner.handle_async_request(request)
        except BaseException:
            observation.http_status = 0
            raise
        observation.http_status = response.status_code
        return response

    async def aclose(self):
        await self._inner.aclose()
