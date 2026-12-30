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

"""Dependency-free registry for the default integration case order."""

DEFAULT_E2E_CASES = (
    "agentscope/a2a",
    "agentscope/a2a/streaming_provider",
    "agentscope/a2a/console_consumer",
    "agentscope/a2a/state_resume",
    "agentscope/a2a-auto-discovery",
    "agentscope/a2a/skill",
    "agentscope/a2a/dynamic_skill",
    "agentscope/mcp",
    "agentscope/mcp/agent",
    "agentscope/runtime",
    "agentscope/runtime/multi_agent",
    "agentscope/skill/published",
    "agentscope/skill/mounted",
    "agentscope/skill/console_agent",
    "agentscope/agent_service",
    "langgraph/a2a",
    "langgraph/a2a-auto-discovery",
    "langgraph/remote_graph",
    "langgraph/mcp",
    "langgraph/mcp/agent",
    "langgraph/skill/published",
    "langgraph/skill/mounted",
    "langgraph/skill/console_agent",
    "langgraph/a2a/dynamic_skill",
    "langgraph/a2a/agentcard",
)

MONITORING_CASE = "agentscope/monitoring"
MONITORING_CASES = (MONITORING_CASE, "langgraph/monitoring")
DEFAULT_CLOUD_CASES = DEFAULT_E2E_CASES + MONITORING_CASES
DEFAULT_CLOUD_SELECTOR = "agentscope"
