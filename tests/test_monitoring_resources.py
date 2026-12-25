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

"""Ownership and error propagation coverage for monitoring cleanup."""

import json

import pytest

from integration.monitoring import resources


def _state():
    return {
        "namespace": "ns",
        "run_id": "run-1",
        "owner": resources.OWNER,
        "mcp": {"namespace": "ns", "name": "mcp", "id": "mcp-id"},
    }


def _service(*, run_id="run-1", service_id="mcp-id"):
    return {
        "id": service_id,
        "namespace": "ns",
        "name": "mcp",
        "metadata": {
            resources.OWNER_KEY: resources.OWNER,
            resources.RUN_KEY: run_id,
        },
    }


def test_cleanup_refuses_to_deregister_an_unowned_service(monkeypatch):
    calls = []
    monkeypatch.setattr(resources, "query_service", lambda *_args: _service(run_id="other"))
    monkeypatch.setattr(
        resources, "deregister_instances",
        lambda *_args: calls.append("deregister") or [],
    )
    monkeypatch.setattr(
        resources, "delete_owned_service",
        lambda *_args: calls.append("delete") or [],
    )

    result = resources.cleanup_resources(
        object(), _state(), grpc_address="127.0.0.1:8091", timeout=0.01,
    )

    assert calls == []
    assert result["ok"] is False
    assert result["remaining"] == ["mcp"]
    assert "refusing to deregister or delete unowned service ns/mcp" in result["errors"]
    assert result["attempts"] == {"mcp": 1}


def test_cleanup_refuses_a_reused_service_id(monkeypatch):
    calls = []
    monkeypatch.setattr(resources, "query_service", lambda *_args: _service(service_id="other"))
    monkeypatch.setattr(
        resources, "deregister_instances",
        lambda *_args: calls.append("deregister") or [],
    )

    result = resources.cleanup_resources(
        object(), _state(), grpc_address="127.0.0.1:8091", timeout=0.01,
    )

    assert calls == []
    assert result["ok"] is False
    assert "refusing to deregister or delete unowned service ns/mcp" in result["errors"]
    assert result["attempts"] == {"mcp": 1}


def test_cleanup_reports_deregister_errors_without_deleting(monkeypatch):
    calls = []
    clock = [0.0]

    def sleep(seconds):
        clock[0] += max(seconds, 1.0)

    monkeypatch.setattr(resources.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(resources.time, "sleep", sleep)
    monkeypatch.setattr(resources, "query_service", lambda *_args: _service())
    monkeypatch.setattr(
        resources, "deregister_instances",
        lambda *_args: ["deregister failed"],
    )
    monkeypatch.setattr(
        resources, "delete_owned_service",
        lambda *_args: calls.append("delete") or [],
    )

    result = resources.cleanup_resources(
        object(), _state(), grpc_address="127.0.0.1:8091", timeout=2.5,
    )

    assert calls == []
    assert result["ok"] is False
    assert result["remaining"] == ["mcp"]
    assert result["errors"] == ["deregister failed"]
    assert result["attempts"] == {"mcp": 3}


def test_cleanup_does_not_retry_console_auth_failures(monkeypatch):
    def deny(*_args):
        raise RuntimeError("querying service failed (HTTP 403): {'code': 403002}")

    monkeypatch.setattr(resources, "query_service", deny)
    result = resources.cleanup_resources(
        object(), _state(), grpc_address="127.0.0.1:8091", timeout=15.0,
    )

    assert result["ok"] is False
    assert result["remaining"] == ["mcp"]
    assert result["attempts"] == {"mcp": 1}
    assert "403002" in result["errors"][0]


def test_cleanup_deregisters_before_deleting_an_owned_service(monkeypatch):
    calls = []
    monkeypatch.setattr(resources, "query_service", lambda *_args: _service())
    monkeypatch.setattr(
        resources, "deregister_instances",
        lambda *_args: calls.append("deregister") or [],
    )
    monkeypatch.setattr(
        resources, "delete_owned_service",
        lambda *_args: calls.append("delete") or [],
    )

    result = resources.cleanup_resources(
        object(), _state(), grpc_address="127.0.0.1:8091", timeout=0.01,
    )

    assert calls == ["deregister", "delete"]
    assert result == {
        "ok": True, "remaining": [], "errors": [], "attempts": {"mcp": 1},
    }


def test_prepare_records_pending_intent_before_creating_services(
    monkeypatch, tmp_path,
):
    state_path = tmp_path / "resources.json"
    monkeypatch.setattr(resources, "ensure_namespace", lambda *_args: None)

    def fail_create(*_args, **_kwargs):
        raise RuntimeError("create interrupted")

    monkeypatch.setattr(resources, "create_service", fail_create)
    with pytest.raises(RuntimeError, match="create interrupted"):
        resources.prepare_resources(
            object(), "ns", "run-1", "agent-1", "mcp-1", state_path=state_path,
        )

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["agent"] == {
        "namespace": "ns",
        "name": "agent-1",
        "service_type": resources.SERVICE_AI_AGENT,
        "id": "",
        "pending": True,
    }
    assert "mcp" not in state
