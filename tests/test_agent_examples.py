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

import asyncio
from types import SimpleNamespace

import pytest
from agentscope.message import Msg, ToolResultBlock, UserMsg

from examples import _support
from examples.agentscope import _common
from examples.agentscope._mock import DemoChatModel, _last_tool_result


def test_agent_service_bounds_and_expires_session_agents(monkeypatch):
    import httpx

    from examples.agentscope.agent_service import main as agent_service

    now = 100.0
    monkeypatch.setattr(agent_service.time, "monotonic", lambda: now)
    app = agent_service.create_agent_service(max_sessions=2, session_ttl=10)

    async def check():
        nonlocal now
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
            for session_id in ("first", "second"):
                response = await client.post(
                    "/chat", json={"session_id": session_id, "message": "hello"},
                )
                assert response.status_code == 200
            assert (await client.get("/health")).json()["sessions"] == 2

            now += 11
            assert (await client.get("/health")).json()["sessions"] == 0

            for session_id in ("third", "fourth", "fifth"):
                response = await client.post(
                    "/chat", json={"session_id": session_id, "message": "hello"},
                )
                assert response.status_code == 200
            assert (await client.get("/health")).json()["sessions"] == 2

    asyncio.run(check())


def test_agent_service_rejects_invalid_session_bounds():
    from examples.agentscope.agent_service.main import create_agent_service

    with pytest.raises(ValueError, match="max_sessions"):
        create_agent_service(max_sessions=0)
    with pytest.raises(ValueError, match="session_ttl"):
        create_agent_service(session_ttl=-1)


def test_tool_result_does_not_leak_into_the_next_user_turn():
    messages = [
        UserMsg(name="user", content="first"),
        Msg(
            name="agent",
            role="assistant",
            content=[
                ToolResultBlock(
                    id="result-1",
                    name="get_weather",
                    output="Sunny",
                )
            ],
        ),
        UserMsg(name="user", content="second"),
    ]
    assert _last_tool_result(messages) == ""


def test_tool_result_is_used_inside_the_current_turn():
    messages = [
        UserMsg(name="user", content="weather"),
        Msg(
            name="agent",
            role="assistant",
            content=[
                ToolResultBlock(
                    id="result-1",
                    name="get_weather",
                    output="Sunny",
                )
            ],
        ),
    ]
    assert _last_tool_result(messages) == "Sunny"


def test_demo_model_selects_discovered_mcp_echo_tool():
    model = DemoChatModel(stream=False)
    call = asyncio.run(
        model._reply_for_text(
            "hello",
            {"mcp__polaris_example__echo_text"},
        )
    )
    assert call.name == "mcp__polaris_example__echo_text"
    assert call.input == '{"text": "hello"}'


def test_example_mcp_server_exposes_read_only_echo_tool():
    pytest.importorskip("mcp.server")
    from examples.agentscope.mcp.agent.server import create_mcp_server

    server = create_mcp_server("example")
    assert server.name == "example"


def test_get_local_host_returns_tcp_source_ip_for_polaris(monkeypatch):
    calls = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def getsockname(self):
            return ("10.6.85.49", 54321)

    def create_connection(address, *, timeout):
        calls.append((address, timeout))
        return Connection()

    monkeypatch.setattr(_support.socket, "create_connection", create_connection)

    assert _support.getLocalHost("1.14.219.4:8091") == "10.6.85.49"
    assert calls == [(("1.14.219.4", 8091), 2)]


def test_server_address_uses_effective_config_without_cli_override(monkeypatch):
    from polaris.pkg.config.api import Configuration

    config = Configuration()
    config.set_default()
    config.get_global().get_server_connector().addresses = ["1.14.219.4:8091"]
    monkeypatch.setattr(
        _common,
        "Configuration",
        SimpleNamespace(from_file=lambda _: config),
    )

    assert (
        _common.server_address(SimpleNamespace(address=None, config="/tmp/polaris.yaml"))
        == "1.14.219.4:8091"
    )
    assert (
        _common.server_address(
            SimpleNamespace(address="127.0.0.1:8091", config="/tmp/polaris.yaml")
        )
        == "127.0.0.1:8091"
    )
