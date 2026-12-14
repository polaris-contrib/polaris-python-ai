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

import pytest

pytest.importorskip("a2a.types")

from a2a.types import (
    AgentCard,
    AgentCardSignature,
    AgentInterface,
    AgentProvider,
    AgentSkill,
)
from agentscope.skill import Skill

from polaris_ai.agentscope import (
    PolarisAgentCardTemplate,
    build_agent_card,
    build_agent_card_document,
)
from polaris_ai.agentscope.cards import listener_url


def skill(name="weather"):
    return Skill(
        name=name,
        description=f"{name} lookup",
        dir=".",
        markdown="instructions",
        updated_at=0,
    )


def test_build_agent_card_maps_native_skills_and_modes():
    native = AgentSkill(id="native", name="native", description="native skill", tags=["x"])
    card = build_agent_card(
        name="weather-agent",
        url="https://agent.example/a2a",
        description="Weather",
        skills=[native, skill()],
        input_modes=["text/plain", "application/json"],
        output_modes=["text/plain"],
        streaming=False,
    )
    assert isinstance(card, AgentCard)
    assert card.name == "weather-agent"
    assert card.supported_interfaces[0].url == "https://agent.example/a2a"
    assert [item.name for item in card.skills] == ["native", "weather"]
    assert card.default_input_modes == ["text/plain", "application/json"]
    assert not card.capabilities.streaming


def test_card_template_can_override_skills_per_agent():
    template = PolarisAgentCardTemplate(
        description="Template",
        version="2.0",
        protocol_binding="HTTP+JSON",
        skills=(skill("default-skill"),),
    )
    card = template.build("agent", "http://127.0.0.1:8080/a2a", skills=[skill("runtime")])
    assert card.version == "2.0"
    assert card.supported_interfaces[0].protocol_binding == "HTTP+JSON"
    assert [item.name for item in card.skills] == ["runtime"]


def test_build_agent_card_accepts_multiple_native_interfaces():
    interfaces = [
        AgentInterface(
            url="http://10.0.0.1:8080/a2a",
            protocol_binding="JSONRPC",
            protocol_version="1.0",
        ),
        AgentInterface(
            url="http://10.0.0.1:9090/a2a",
            protocol_binding="GRPC",
            protocol_version="1.0",
        ),
    ]
    card = build_agent_card(
        name="multi-transport-agent",
        interfaces=interfaces,
        version="2.3.1",
    )
    assert [item.url for item in card.supported_interfaces] == [
        "http://10.0.0.1:8080/a2a",
        "http://10.0.0.1:9090/a2a",
    ]
    assert [item.protocol_binding for item in card.supported_interfaces] == [
        "JSONRPC",
        "GRPC",
    ]


def test_build_agent_card_rejects_url_and_interfaces_together():
    with pytest.raises(ValueError, match="either url or interfaces"):
        build_agent_card(
            name="agent",
            url="http://10.0.0.1:8080",
            interfaces=[
                AgentInterface(
                    url="http://10.0.0.1:9090",
                    protocol_binding="GRPC",
                    protocol_version="1.0",
                )
            ],
        )


def test_build_agent_card_maps_extended_metadata_and_signatures():
    signature = AgentCardSignature(
        protected="protected",
        signature="signature",
        header={"alg": "Ed25519"},
    )
    document = build_agent_card_document(
        name="order-agent",
        url="http://10.0.0.1:8080/a2a",
        version="2.1.0",
        provider=AgentProvider(organization="example", url="https://example.com"),
        documentation_url="https://example.com/docs",
        icon_url="https://example.com/icon.png",
        push_notifications=True,
        extended_agent_card=True,
        signatures=[signature],
    )
    assert document.host == "10.0.0.1"
    assert document.a2a_version == "1.0"
    assert document.card.provider.organization == "example"
    assert document.card.capabilities.push_notifications
    assert document.card.capabilities.extended_agent_card
    assert document.card.signatures[0].protected == "protected"
    assert '"signatures"' in document.payload


def test_client_card_view_does_not_rewrite_registered_payload():
    document = build_agent_card_document(
        name="signed-agent",
        url="http://10.0.0.1:8080/a2a",
        signatures=[AgentCardSignature(protected="p", signature="s", header={"alg": "Ed25519"})],
    )
    from polaris_ai.a2a.resolver import ResolvedAgentCard

    resolved = ResolvedAgentCard(
        instance_id="i-1",
        host="10.0.0.1",
        port=1,
        version="1.0.0",
        card=document.card,
        card_json=document.payload,
        a2a_version="1.0",
        interface=document.card.supported_interfaces[0],
    )
    view = resolved.client_card()
    assert len(view.supported_interfaces) == 1
    assert resolved.card_json == document.payload
    assert resolved.card.signatures[0].protected == "p"


def test_template_keeps_skills_positional_argument():
    template = PolarisAgentCardTemplate(
        "desc", "1.0", "JSONRPC", "1.0", ("text/plain",), ("text/plain",), False, (skill(),),
    )
    card = template.build("agent", "http://127.0.0.1:8080/")
    assert [item.name for item in card.skills] == ["weather"]
    assert not card.capabilities.push_notifications


def test_listener_document_builds_from_ready_endpoint():
    template = PolarisAgentCardTemplate(version="3.0")
    document = template.build_from_listener(
        "agent",
        "10.0.0.1",
        8080,
        path="/a2a",
        skills=[skill("runtime")],
    )
    assert document.card.supported_interfaces[0].url == "http://10.0.0.1:8080/a2a"
    assert document.card.version == "3.0"
    assert document.host == "10.0.0.1"


def test_listener_url_rejects_invalid_endpoint_values():
    for kwargs in (
        {"host": "", "port": 8080},
        {"host": "10.0.0.1", "port": 0},
        {"host": "10.0.0.1", "port": 8080, "scheme": "ftp"},
        {"host": "10.0.0.1", "port": 8080, "path": "a2a"},
        {"host": "10.0.0.1", "port": 8080, "path": "/a2a?x=1"},
    ):
        with pytest.raises(ValueError):
            listener_url(**kwargs)


def test_listener_url_brackets_a_bare_ipv6_address():
    template = PolarisAgentCardTemplate(version="2.0")
    document = template.build_from_listener("agent", "::1", 8091)
    assert document.card.supported_interfaces[0].url == "http://[::1]:8091/"
    assert document.host == "::1"
    assert listener_url("[::1]", 8091, path="/a2a") == "http://[::1]:8091/a2a"
    assert listener_url("10.0.0.1", 8091) == "http://10.0.0.1:8091/"
