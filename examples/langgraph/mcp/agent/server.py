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

"""MCP fixture shared with the AgentScope example."""

from examples.agentscope.mcp.agent.server import create_mcp_app, create_mcp_server

__all__ = ["create_mcp_app", "create_mcp_server"]


if __name__ == "__main__":
    create_mcp_server("langgraph-echo").run(transport="stdio")
