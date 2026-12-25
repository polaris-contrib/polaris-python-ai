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

"""Compatibility boundary for private AgentScope and MCP HTTP surfaces.

HTTP status observation needs three implementation details that are not public
APIs: AgentScope's HTTP-client factory, MCP's default timeout constants and the
``AsyncClient._transport`` slot. Keeping them here makes version drift visible
and lets the caller degrade with an explicit warning instead of silently losing
observation.
"""

from __future__ import annotations

import importlib
import importlib.metadata
from dataclasses import dataclass

DEFAULT_TIMEOUT = 30.0
DEFAULT_SSE_READ_TIMEOUT = 300.0
TESTED_AGENTSCOPE_SERIES = ("2.0",)
TESTED_MCP_SERIES = ("2.3",)


@dataclass(frozen=True)
class PrivateSurface:
    """One snapshot of the private surfaces used by MCP call observation."""

    http_client_factory: object | None
    default_timeout: float
    default_sse_read_timeout: float
    agentscope_version: str
    mcp_version: str
    issues: tuple[str, ...]


def _distribution_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _tested(version: str, series: tuple[str, ...]) -> bool:
    return version == "unknown" or any(version.startswith(f"{item}.") for item in series)


def load_private_surface() -> PrivateSurface:
    """Resolve the current private surfaces without caching patched factories."""
    issues: list[str] = []
    factory = None
    try:
        agentscope_client = importlib.import_module("agentscope.mcp._mcp_client")
    except ImportError:
        issues.append("agentscope.mcp._mcp_client is unavailable")
    else:
        factory = getattr(agentscope_client, "create_mcp_http_client", None)
        if not callable(factory):
            factory = None
            issues.append("agentscope.mcp._mcp_client.create_mcp_http_client is unavailable")

    default_timeout = DEFAULT_TIMEOUT
    default_sse_read_timeout = DEFAULT_SSE_READ_TIMEOUT
    try:
        mcp_http_utils = importlib.import_module("mcp.shared._httpx_utils")
    except ImportError:
        issues.append("mcp.shared._httpx_utils is unavailable; using fallback timeouts")
    else:
        value = getattr(mcp_http_utils, "MCP_DEFAULT_TIMEOUT", None)
        if isinstance(value, (int, float)):
            default_timeout = float(value)
        value = getattr(mcp_http_utils, "MCP_DEFAULT_SSE_READ_TIMEOUT", None)
        if isinstance(value, (int, float)):
            default_sse_read_timeout = float(value)

    agentscope_version = _distribution_version("agentscope")
    mcp_version = _distribution_version("mcp")
    if not _tested(agentscope_version, TESTED_AGENTSCOPE_SERIES):
        issues.append(
            f"agentscope {agentscope_version} is outside tested "
            f"{'.'.join(TESTED_AGENTSCOPE_SERIES)}.x",
        )
    if not _tested(mcp_version, TESTED_MCP_SERIES):
        issues.append(
            f"mcp {mcp_version} is outside tested {'.'.join(TESTED_MCP_SERIES)}.x",
        )
    return PrivateSurface(
        http_client_factory=factory,
        default_timeout=default_timeout,
        default_sse_read_timeout=default_sse_read_timeout,
        agentscope_version=agentscope_version,
        mcp_version=mcp_version,
        issues=tuple(issues),
    )


def create_http_client(**kwargs):
    """Create an AgentScope HTTP client or return ``None`` for local fallback."""
    surface = load_private_surface()
    factory = surface.http_client_factory
    if not callable(factory):
        return None, surface
    return factory(**kwargs), surface


def install_observing_transport(client, transport_type) -> tuple[bool, str]:
    """Wrap the private client transport, returning an explicit failure reason."""
    transport = getattr(client, "_transport", None)
    if transport is None:
        return False, "HTTP client has no private _transport attribute"
    if isinstance(transport, transport_type):
        return True, ""
    try:
        setattr(client, "_transport", transport_type(transport))
    except Exception as error:
        return False, f"cannot wrap HTTP client _transport: {error!r}"
    return True, ""
