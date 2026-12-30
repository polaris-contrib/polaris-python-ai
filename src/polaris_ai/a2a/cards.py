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

"""Reusable native AgentCard construction."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from ._card import A2A_VERSION_10, prepare_agent_card

try:
    from a2a.types import (
        AgentCapabilities,
        AgentCard,
        AgentInterface,
        AgentSkill,
    )
except ImportError as error:
    raise ImportError(
        "AgentCard construction requires pip install 'polaris-python-ai[a2a]'."
    ) from error


def _agent_skill(skill) -> AgentSkill:
    if isinstance(skill, AgentSkill):
        return skill
    name = getattr(skill, "name", "")
    description = getattr(skill, "description", "")
    if not name:
        raise ValueError("Agent Skill requires a name")
    return AgentSkill(
        id=getattr(skill, "resource_name", "") or name,
        name=name, description=description, tags=["polaris"],
    )


def _capabilities(
    *,
    streaming: bool,
    push_notifications: bool | None,
    extended_agent_card: bool | None,
    extensions,
) -> AgentCapabilities:
    return AgentCapabilities(
        streaming=streaming,
        push_notifications=bool(push_notifications),
        extended_agent_card=bool(extended_agent_card),
        extensions=list(extensions or ()),
    )


def build_agent_card(
    *,
    name: str,
    url: str | None = None,
    interfaces: Sequence[AgentInterface] | None = None,
    description: str = "",
    version: str = "1.0.0",
    protocol_binding: str = "JSONRPC",
    protocol_version: str = "1.0",
    skills: Sequence = (),
    input_modes: Sequence[str] = ("text/plain",),
    output_modes: Sequence[str] = ("text/plain",),
    streaming: bool = True,
    push_notifications: bool | None = None,
    extended_agent_card: bool | None = None,
    extensions: Sequence | None = None,
    provider=None,
    documentation_url: str = "",
    icon_url: str = "",
    security_schemes: Mapping | None = None,
    security_requirements: Sequence | None = None,
    signatures: Sequence | None = None,
) -> AgentCard:
    """Build a native A2A card while preserving framework-owned types."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Agent name is required")
    if interfaces is not None and url:
        raise ValueError("provide either url or interfaces, not both")
    if interfaces is None:
        if not isinstance(url, str) or not url.strip():
            raise ValueError("Agent URL or interfaces are required")
        selected_interfaces = [
            AgentInterface(
                url=url,
                protocol_binding=protocol_binding,
                protocol_version=protocol_version,
            )
        ]
    else:
        selected_interfaces = list(interfaces)
        if not selected_interfaces:
            raise ValueError("Agent interfaces must not be empty")
        if any(not isinstance(item, AgentInterface) for item in selected_interfaces):
            raise ValueError("interfaces must contain AgentInterface objects")
    selected_skills = {}
    for skill in skills:
        agent_skill = _agent_skill(skill)
        if agent_skill.id in selected_skills:
            raise ValueError(f"Duplicate AgentCard Skill ID {agent_skill.id!r}")
        selected_skills[agent_skill.id] = agent_skill
    return AgentCard(
        name=name.strip(),
        description=description,
        version=version,
        supported_interfaces=selected_interfaces,
        capabilities=_capabilities(
            streaming=streaming,
            push_notifications=push_notifications,
            extended_agent_card=extended_agent_card,
            extensions=extensions,
        ),
        default_input_modes=list(input_modes),
        default_output_modes=list(output_modes),
        skills=list(selected_skills.values()),
        provider=provider,
        documentation_url=documentation_url,
        icon_url=icon_url,
        security_schemes=dict(security_schemes or {}),
        security_requirements=list(security_requirements or ()),
        signatures=list(signatures or ()),
    )


@dataclass(frozen=True)
class PolarisAgentCardDocument:
    """A native card, its exact registration payload and instance identity."""

    card: AgentCard
    payload: str
    a2a_version: str = A2A_VERSION_10
    host: str = ""


def build_agent_card_document(**kwargs) -> PolarisAgentCardDocument:
    """Build and validate one card for registration."""
    card = build_agent_card(**kwargs)
    prepared = prepare_agent_card(card)
    return PolarisAgentCardDocument(
        card=card,
        payload=prepared.payload,
        a2a_version=prepared.a2a_version,
        host=prepared.host,
    )


def listener_url(host: str, port: int, *, path: str = "/", scheme: str = "http") -> str:
    """Build one interface URL from an already listening endpoint."""
    if not isinstance(host, str) or not host.strip():
        raise ValueError("listener host is required")
    host = host.strip()
    if ":" in host and not host.startswith("["):
        # A bare IPv6 literal must be bracketed inside a URL authority.
        host = f"[{host}]"
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("listener port must be an integer in 1..65535")
    if scheme not in ("http", "https"):
        raise ValueError("listener scheme must be http or https")
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        raise ValueError("listener path must be an absolute path")
    if "?" in path or "#" in path:
        raise ValueError("listener path must not contain a query or fragment")
    return f"{scheme}://{host}:{port}{path}"


@dataclass(frozen=True)
class PolarisAgentCardTemplate:
    """Reusable card defaults; only endpoint and runtime Skills vary per Agent."""

    description: str = ""
    version: str = "1.0.0"
    protocol_binding: str = "JSONRPC"
    protocol_version: str = "1.0"
    input_modes: tuple[str, ...] = ("text/plain",)
    output_modes: tuple[str, ...] = ("text/plain",)
    streaming: bool = True
    skills: tuple = field(default_factory=tuple)
    push_notifications: bool | None = None
    extended_agent_card: bool | None = None
    extensions: tuple = field(default_factory=tuple)
    provider: object = None
    documentation_url: str = ""
    icon_url: str = ""
    security_schemes: Mapping | None = None
    security_requirements: tuple = field(default_factory=tuple)
    signatures: tuple = field(default_factory=tuple)

    def _options(self, skills: Sequence) -> dict:
        selected = tuple(skills) if skills else self.skills
        return {
            "description": self.description,
            "version": self.version,
            "protocol_binding": self.protocol_binding,
            "protocol_version": self.protocol_version,
            "skills": selected,
            "input_modes": self.input_modes,
            "output_modes": self.output_modes,
            "streaming": self.streaming,
            "push_notifications": self.push_notifications,
            "extended_agent_card": self.extended_agent_card,
            "extensions": self.extensions,
            "provider": self.provider,
            "documentation_url": self.documentation_url,
            "icon_url": self.icon_url,
            "security_schemes": self.security_schemes,
            "security_requirements": self.security_requirements,
            "signatures": self.signatures,
        }

    def build(self, name: str, url: str, *, skills: Sequence = ()) -> AgentCard:
        return build_agent_card(name=name, url=url, **self._options(skills))

    def build_document(
        self,
        name: str,
        url: str,
        *,
        skills: Sequence = (),
    ) -> PolarisAgentCardDocument:
        return build_agent_card_document(name=name, url=url, **self._options(skills))

    def build_from_listener(
        self,
        name: str,
        host: str,
        port: int,
        *,
        path: str = "/",
        scheme: str = "http",
        skills: Sequence = (),
    ) -> PolarisAgentCardDocument:
        """Build a registration document from a ready listener."""
        return self.build_document(
            name,
            listener_url(host, port, path=path, scheme=scheme),
            skills=skills,
        )
