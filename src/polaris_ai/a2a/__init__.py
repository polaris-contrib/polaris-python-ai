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

"""Framework-independent A2A registration and card discovery."""

from polaris_ai._version import __version__

from ._card import A2A_VERSION_03, A2A_VERSION_10, SUPPORTED_A2A_VERSIONS
from .auto_discovery import (
    AgentCandidate,
    AgentSkillSummary,
    AutoDiscoveryRun,
    CandidatePool,
    DiscoverResult,
    HttpClientA2AInvoker,
    InvocationResult,
    PolarisAutoDiscovery,
    StaticAgentTarget,
    catalog_error_reason,
    credential_fingerprint,
    rank_services,
    resolve_top_k,
    validate_query,
    validate_task,
)
from .cards import (
    PolarisAgentCardDocument,
    PolarisAgentCardTemplate,
    build_agent_card,
    build_agent_card_document,
    listener_url,
)
from .chain import (
    CHAIN_ID_HEADER,
    HOP_COUNT_HEADER,
    MAX_CHAIN_HOPS,
    MAX_HOPS_HEADER,
    A2AChainContext,
    A2AChainMiddleware,
    ChainHeaderError,
    ChainHopLimitError,
    chain_context,
    chain_headers,
    get_chain_context,
    install_chain_middleware,
    new_chain_context,
    parse_chain_headers,
    set_chain_context,
    set_chain_headers,
)
from .registry import A2ATransport, PolarisA2ARegistrar, RegisteredInstance
from .resolver import (
    CONSUMER_BINDINGS,
    AgentCardNotFoundError,
    PolarisA2AResolver,
    ResolvedAgentCard,
    UnsupportedProtocolBindingError,
    normalize_protocol_binding,
    select_interface,
)
from .server import AgentCardUpdateResult, PolarisA2AServerRegistration, wrap_agent_asgi_app

__all__ = [
    "A2ATransport",
    "CONSUMER_BINDINGS",
    "A2A_VERSION_03",
    "A2A_VERSION_10",
    "SUPPORTED_A2A_VERSIONS",
    "PolarisA2ARegistrar",
    "RegisteredInstance",
    "AgentCardNotFoundError",
    "PolarisA2AResolver",
    "ResolvedAgentCard",
    "UnsupportedProtocolBindingError",
    "PolarisA2AServerRegistration",
    "AgentCardUpdateResult",
    "PolarisAgentCardDocument",
    "PolarisAgentCardTemplate",
    "build_agent_card",
    "build_agent_card_document",
    "listener_url",
    "wrap_agent_asgi_app",
    "normalize_protocol_binding",
    "select_interface",
    "AgentCandidate",
    "AgentSkillSummary",
    "AutoDiscoveryRun",
    "CandidatePool",
    "DiscoverResult",
    "HttpClientA2AInvoker",
    "InvocationResult",
    "PolarisAutoDiscovery",
    "StaticAgentTarget",
    "catalog_error_reason",
    "credential_fingerprint",
    "rank_services",
    "resolve_top_k",
    "validate_query",
    "validate_task",
    "CHAIN_ID_HEADER",
    "HOP_COUNT_HEADER",
    "MAX_HOPS_HEADER",
    "MAX_CHAIN_HOPS",
    "A2AChainContext",
    "A2AChainMiddleware",
    "ChainHeaderError",
    "ChainHopLimitError",
    "chain_context",
    "chain_headers",
    "get_chain_context",
    "install_chain_middleware",
    "new_chain_context",
    "parse_chain_headers",
    "set_chain_context",
    "set_chain_headers",
    "__version__",
]
