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

"""Shared AgentCard fixtures for Python, Java and Go consumer checks.

The JSON documents are language neutral. This suite verifies the Python
codec, instance mapping and binding selection; the Java and Go consumers
should read the same files in their own compatibility suites.
"""

import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from unittest import TestCase

from polaris.pkg.model.core import ServiceKey
from polaris.pkg.model.service import Instance
from polarismesh_specification.api.v1.service_manage import service_pb2

from polaris_ai.a2a import PolarisA2AResolver
from polaris_ai.a2a._card import prepare_agent_card
from tests._support import FakeContext, FakeEngine, snapshot

FIXTURES = Path(__file__).parent / "fixtures" / "agentcards"
ROOT = Path(__file__).resolve().parents[1]


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_instance(payload, a2a_version, *, instance_id, port):
    prepared = prepare_agent_card(payload, a2a_version=a2a_version)
    raw = service_pb2.Instance()
    raw.id.value = instance_id
    raw.host.value = prepared.host
    raw.port.value = port
    raw.version.value = prepared.card.version
    raw.healthy.value = True
    raw.metadata["ai-agent-name"] = prepared.card.name
    raw.metadata["ai-agent-card"] = payload
    raw.metadata["ai-a2a-version"] = a2a_version
    return Instance(raw, ServiceKey("default", prepared.card.name)), prepared


def resolver_for(*instances):
    engine = FakeEngine()
    engine.snapshot = snapshot(list(instances))
    return PolarisA2AResolver(FakeContext(engine))


class AgentCardFixtureTests(TestCase):
    def test_legacy_03_card_resolves_declared_transport(self):
        payload = load("legacy-03.json")
        instance, prepared = fixture_instance(
            payload, "0.3", instance_id="legacy-1", port=1,
        )
        self.assertEqual("0.3", prepared.a2a_version)
        self.assertEqual("0.9.0", prepared.card.version)
        resolved = resolver_for(instance).resolve_card("legacy-weather-agent")
        self.assertEqual("http://10.0.0.1:8080/a2a", resolved.endpoint)
        self.assertEqual("JSONRPC", resolved.protocol_binding)
        self.assertEqual(payload, resolved.card_json)

    def test_multi_interface_card_selects_the_requested_binding(self):
        payload = load("v1-multi-interface.json")
        instance, _ = fixture_instance(
            payload, "1.0", instance_id="multi-1", port=1,
        )
        jsonrpc = resolver_for(instance).resolve_card(
            "multi-weather-agent", protocol_binding="JSONRPC",
        )
        self.assertEqual("http://10.0.0.1:8080/a2a", jsonrpc.endpoint)
        http_json = resolver_for(instance).resolve_card(
            "multi-weather-agent", protocol_binding="HTTP+JSON",
        )
        self.assertEqual("http://10.0.0.1:9090/a2a/rest", http_json.endpoint)
        self.assertEqual("0.3", http_json.protocol_version)
        default = resolver_for(instance).resolve_card("multi-weather-agent")
        self.assertEqual("http://10.0.0.1:8080/a2a", default.endpoint)

    def test_signed_card_keeps_the_original_document(self):
        payload = load("v1-signed.json")
        instance, _ = fixture_instance(
            payload, "1.0", instance_id="signed-1", port=1,
        )
        resolved = resolver_for(instance).resolve_card("signed-weather-agent")
        self.assertEqual(payload, resolved.card_json)
        document = json.loads(resolved.card_json)
        self.assertEqual("signed-signature", document["signatures"][0]["signature"])
        view = resolved.client_card()
        self.assertEqual(1, len(view.supported_interfaces))
        self.assertEqual(
            "eyJhbGciOiJFZERTUyJ9",
            resolved.card.signatures[0].protected,
        )

    def test_optional_fields_and_default_port_urls_are_preserved(self):
        payload = load("v1-optional-fields.json")
        instance, prepared = fixture_instance(
            payload, "1.0", instance_id="order-1", port=1,
        )
        self.assertEqual("10.0.0.1", prepared.host)
        self.assertEqual("example", prepared.card.provider.organization)
        self.assertTrue(prepared.card.capabilities.push_notifications)
        self.assertTrue(prepared.card.capabilities.extended_agent_card)
        self.assertEqual(["order-query"], [skill.name for skill in prepared.card.skills])
        resolved = resolver_for(instance).resolve_card("order-agent")
        self.assertEqual("https://10.0.0.1/a2a", resolved.endpoint)
        self.assertEqual("order-agent", resolved.tenant)
        self.assertEqual("1.0", resolved.protocol_version)

    def test_same_ip_supports_multiple_registration_identities(self):
        payload = load("v1-multi-interface.json")
        first, _ = fixture_instance(payload, "1.0", instance_id="i-1", port=1)
        second, _ = fixture_instance(payload, "1.0", instance_id="i-2", port=2)
        resolver = resolver_for(first, second)
        selected_a = resolver.resolve_card(
            "multi-weather-agent", caller_key="caller-a", exclude={"i-2"},
        )
        selected_b = resolver.resolve_card(
            "multi-weather-agent", caller_key="caller-b", exclude={"i-1"},
        )
        self.assertEqual((selected_a.host, selected_a.port), ("10.0.0.1", 1))
        self.assertEqual((selected_b.host, selected_b.port), ("10.0.0.1", 2))
        self.assertEqual(
            ("10.0.0.1", 1),
            resolver.selected_endpoint("multi-weather-agent", caller_key="caller-a"),
        )
        self.assertEqual(
            ("10.0.0.1", 2),
            resolver.selected_endpoint("multi-weather-agent", caller_key="caller-b"),
        )


def test_sdist_contains_runnable_agentcard_fixtures(tmp_path):
    distributions = tmp_path / "dist"
    uv = shutil.which("uv")
    assert uv is not None, "uv is required to build the sdist"
    completed = subprocess.run(
        [
            uv, "build", "--sdist", "--out-dir", str(distributions),
        ],
        cwd=ROOT,
        env={**os.environ, "UV_CACHE_DIR": str(tmp_path / "uv-cache")},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    (archive,) = distributions.glob("*.tar.gz")
    extracted = tmp_path / "sdist"
    with tarfile.open(archive) as source:
        names = source.getnames()
        assert any(name.endswith("tests/fixtures/agentcards/legacy-03.json") for name in names)
        source.extractall(extracted, filter="data")
    (source_root,) = extracted.iterdir()
    completed = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
            "tests/test_agent_card_fixtures.py", "-k", "not sdist",
        ],
        cwd=source_root,
        env={**os.environ, "PYTHONPATH": str(source_root / "src")},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
