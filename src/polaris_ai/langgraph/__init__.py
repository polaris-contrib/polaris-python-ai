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

"""Polaris registration, discovery, and RemoteGraph routing for LangGraph."""

from importlib import import_module

from polaris_ai._version import __version__

from .auto_discovery import PolarisLangGraphAutoDiscovery, TurnContext
from .config import (
    PolarisLangGraphA2AAutoDiscoveryConfig,
    PolarisLangGraphConfig,
    PolarisLangGraphDiscoveryConfig,
    PolarisLangGraphRegistryConfig,
)
from .context import PolarisLangGraphContext
from .registry import (
    LangGraphTransport,
    PolarisLangGraphRegistrar,
    RegisteredInstance,
)
from .remote import PolarisRemoteGraph
from .resolver import (
    LangGraphEndpoint,
    LangGraphEndpointNotFoundError,
    PolarisLangGraphResolver,
)

__all__ = [
    "LangGraphEndpoint",
    "LangGraphEndpointNotFoundError",
    "LangGraphTransport",
    "PolarisLangGraphA2AAutoDiscoveryConfig",
    "PolarisLangGraphAutoDiscovery",
    "PolarisLangGraphConfig",
    "PolarisLangGraphContext",
    "PolarisLangGraphMCPClient",
    "PolarisLangGraphSkillLoader",
    "PolarisLangGraphTools",
    "PolarisSkillSnapshot",
    "PolarisLangGraphDiscoveryConfig",
    "PolarisLangGraphRegistrar",
    "PolarisLangGraphRegistryConfig",
    "PolarisLangGraphResolver",
    "PolarisRemoteGraph",
    "RegisteredInstance",
    "TurnContext",
    "create_langgraph_a2a_app",
    "__version__",
]


def __getattr__(name: str):
    if name == "PolarisLangGraphMCPClient":
        module = ".mcp"
    elif name in ("PolarisLangGraphSkillLoader", "PolarisSkillSnapshot"):
        module = ".skill"
    elif name == "PolarisLangGraphTools":
        module = ".tools"
    elif name == "create_langgraph_a2a_app":
        module = ".a2a"
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
