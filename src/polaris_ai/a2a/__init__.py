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
from .server import PolarisA2AServerRegistration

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
    "normalize_protocol_binding",
    "select_interface",
    "__version__",
]
