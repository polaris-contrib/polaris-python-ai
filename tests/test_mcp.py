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
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
from collections.abc import AsyncGenerator
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import pytest

pytest.importorskip("agentscope.mcp")

import httpx2
import psutil
from agentscope.mcp import HttpMCPConfig, MCPClient
from agentscope.message import TextBlock, ToolCallBlock, ToolResultState
from agentscope.state import AgentState
from agentscope.tool import ToolChunk, Toolkit
from mcp.server import MCPServer
from polaris.pkg.model.contract import (
    ServiceContract,
    ServiceFeature,
    ServiceFeatureStatus,
    ServiceFeatureType,
)
from polaris.pkg.model.service import ServiceInstances
from polarismesh_specification.api.v1.service_manage import response_pb2, service_pb2

from polaris_ai.agentscope import (
    IncompatibleMCPToolsError,
    PolarisAgentConfig,
    PolarisAgentRuntime,
    PolarisMCPClientPool,
    PolarisMCPResolver,
)
from polaris_ai.agentscope._mcp_compat import (
    install_observing_transport,
    load_private_surface,
)
from polaris_ai.agentscope.config import PolarisA2AConfig, PolarisMCPConfig, PolarisSkillConfig
from polaris_ai.agentscope.mcp import PolarisMCPClient, PolarisStdioMCPClient
from polaris_ai.metrics import PolarisAIMetrics
from tests._support import FakeContext, FakeEngine


async def _async_noop(*_args, **_kwargs):
    return None


def instance(
    host="127.0.0.1",
    port=8080,
    protocol="mcp-streamable-http",
    *,
    version="server-v1",
    protocol_versions="2025-06-18",
):
    raw = service_pb2.Instance(
        id={"value": f"{host}:{port}"},
        host={"value": host},
        port={"value": port},
        healthy={"value": True},
        weight={"value": 100},
        protocol={"value": protocol},
        version={"value": version},
        metadata={
            "mcp-server-name": "search-mcp",
            "mcp-protocol-version": protocol_versions,
            "mcp-endpoint-path": "/sse" if protocol == "mcp-sse" else "/mcp",
        },
    )
    return ServiceInstances.new_from_discover_rsp(response_pb2.DiscoverResponse(
        service={"name": {"value": "search-mcp"}, "namespace": {"value": "default"}},
        instances=[raw],
    )).instances[0]


class FakeWatch:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


class FakeConsumer:
    def __init__(self, instances, contract=None):
        self.instances = list(instances)
        self.contract = contract
        self.watch_calls = []
        self.watches = []
        self.contract_calls = []
        self.reported = []

    async def async_get_healthy_instances(self, request):
        instances = list(self.instances)
        return types.SimpleNamespace(get_instances=lambda: instances)

    async def async_get_service_contract(self, request):
        self.contract_calls.append(request)
        if isinstance(self.contract, Exception):
            raise self.contract
        return self.contract

    async def async_watch_service(self, request, listener):
        self.watch_calls.append((request, listener))
        watch = FakeWatch()
        self.watches.append(watch)
        return watch

    async def async_unwatch_service(self, watch):
        await watch.close()

    async def async_update_service_call_result(self, result):
        self.reported.append(result)


class FakeClient:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.connected = False
        self.closed = False
        self.is_stateful = kwargs["is_stateful"]

    async def connect(self):
        self.connected = True

    async def close(self):
        self.closed = True


class FakeReporter:
    def __init__(self):
        self.calls = []

    async def report(self, **kwargs):
        self.calls.append(kwargs)


class FakeTool:
    def __init__(self, name, description="echo", input_schema=None, output_schema=None):
        self.name = name
        self.description = description
        self.input_schema = input_schema or {
            "type": "object",
            "properties": {},
        }
        self.output_schema = output_schema
        self.annotations = None
        self.calls = 0
        self.started = None
        self.release = None

    async def call(self, **kwargs):
        self.calls += 1
        if self.started is not None:
            self.started.set()
        if self.release is not None:
            await self.release.wait()
        return "result"

    async def check_permissions(self):
        return "allow"


class FakeReplica:
    """One physical MCP replica with call reference counting."""

    def __init__(self, instance_id, tools, disable_tools=None):
        self._polaris_instance_id = instance_id
        self._polaris_calls = 0
        self._polaris_retired = False
        self.tools = list(tools)
        self.disable_tools = disable_tools
        self.closed = False
        self.is_stateful = False

    async def list_all_raw_tools(self):
        return list(self.tools)

    async def list_raw_tools(self):
        return list(self.tools)

    async def get_tool(self, name):
        tool = next((item for item in self.tools if item.name == name), None)
        if tool is None:
            raise ValueError(name)
        original = tool.call

        async def counted(**kwargs):
            self._polaris_calls += 1
            try:
                return await original(**kwargs)
            finally:
                self._polaris_calls -= 1
                if self._polaris_retired and self._polaris_calls == 0:
                    await self.close()

        tool.call = counted
        return tool

    async def close(self):
        self.closed = True


def disabled_contract(*names):
    return ServiceContract(
        "default", "search-mcp", service_features=[
            ServiceFeature(ServiceFeatureType.MCP_TOOL, name, status=ServiceFeatureStatus.DISABLED)
            for name in names
        ],
    )


class MCPTests(IsolatedAsyncioTestCase):
    def test_private_surface_is_explicit_about_missing_transport(self):
        class Transport:
            pass

        class Wrapper:
            def __init__(self, inner):
                self.inner = inner

        class Client:
            _transport = None

        installed, issue = install_observing_transport(Client(), Wrapper)
        self.assertFalse(installed)
        self.assertIn("_transport", issue)

        client = Client()
        client._transport = Transport()
        installed, issue = install_observing_transport(client, Wrapper)
        self.assertTrue(installed)
        self.assertEqual("", issue)
        self.assertIsInstance(client._transport, Wrapper)

    def test_current_private_surface_is_available(self):
        surface = load_private_surface()
        self.assertTrue(callable(surface.http_client_factory))
        self.assertGreater(surface.default_timeout, 0)
        self.assertGreater(surface.default_sse_read_timeout, 0)

    async def test_client_close_drains_reporter_off_the_event_loop(self):
        class BlockingReporter:
            def __init__(self):
                self.started = threading.Event()
                self.release = threading.Event()
                self.closed = False

            def close(self, timeout=1.0):
                self.started.set()
                self.release.wait(2)
                self.closed = True
                return True

        reporter = BlockingReporter()
        client = PolarisMCPClient(
            name="search-mcp",
            is_stateful=False,
            mcp_config=HttpMCPConfig(url="http://127.0.0.1:8080/mcp"),
            reporter=reporter,
            service="search-mcp",
            host="127.0.0.1",
            port=8080,
        )
        with patch("agentscope.mcp._mcp_client.MCPClient.close", new=_async_noop):
            closing = asyncio.create_task(client.close())
            self.assertTrue(await asyncio.to_thread(reporter.started.wait, 2))
            self.assertFalse(closing.done())
            await asyncio.sleep(0.05)
            self.assertFalse(closing.done())
            reporter.release.set()
            await asyncio.wait_for(closing, 2)
        self.assertTrue(reporter.closed)

    async def test_pool_shares_one_reporter_across_replicas(self):
        class SharedReporter:
            def __init__(self):
                self.closed = False

            def close(self, timeout=1.0):
                self.closed = True
                return True

        reporter = SharedReporter()
        consumer = FakeConsumer([instance(), instance(port=8081)])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()), client_factory=FakeClient,
            )
            resolver.create_reporter = lambda: self.fail("explicit reporter was discarded")
            pool = PolarisMCPClientPool(
                resolver, "search-mcp", filter_contract=False, reporter=reporter,
            )
            await pool.start()
            self.assertEqual(2, len(pool.clients))
            self.assertEqual(1, len({id(client.kwargs["reporter"])
                                     for client in pool.clients}))
            await pool.close()
        self.assertFalse(reporter.closed)

    async def test_pool_closes_owned_reporter(self):
        class SharedReporter:
            def __init__(self):
                self.closed = False

            def close(self, timeout=1.0):
                self.closed = True
                return True

        reporter = SharedReporter()
        consumer = FakeConsumer([instance()])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()), client_factory=FakeClient,
            )
            resolver.create_reporter = lambda: reporter
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            await pool.close()
        self.assertTrue(reporter.closed)

    async def test_pool_start_failure_closes_owned_reporter(self):
        class SharedReporter:
            def __init__(self):
                self.closed = False

            def close(self, timeout=1.0):
                self.closed = True
                return True

        reporter = SharedReporter()
        consumer = FakeConsumer([instance()])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()), client_factory=FakeClient,
            )
            resolver.create_reporter = lambda: reporter

            async def fail_candidates(*_args, **_kwargs):
                raise RuntimeError("discovery unavailable")

            resolver.async_candidates = fail_candidates
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            with self.assertRaisesRegex(RuntimeError, "discovery unavailable"):
                await pool.start()
        self.assertTrue(reporter.closed)

    async def test_resolver_builds_native_config_and_contract_filter(self):
        contract = ServiceContract(
            "default",
            "search-mcp",
            service_features=[
                ServiceFeature(
                    ServiceFeatureType.MCP_TOOL,
                    "disabled",
                    status=ServiceFeatureStatus.DISABLED,
                ),
                ServiceFeature(
                    ServiceFeatureType.MCP_TOOL,
                    "enabled",
                    status=ServiceFeatureStatus.ENABLED,
                ),
                ServiceFeature(
                    ServiceFeatureType.MCP_RESOURCE,
                    "disabled",
                    status=ServiceFeatureStatus.DISABLED,
                ),
            ],
        )
        consumer = FakeConsumer([instance()], contract)
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()), client_factory=FakeClient,
            )
            client = await resolver.async_create_client("search-mcp")
        self.assertEqual(["disabled"], client.kwargs["disable_tools"])
        self.assertFalse(client.is_stateful)
        config = client.kwargs["mcp_config"]
        self.assertIsInstance(config, HttpMCPConfig)
        self.assertEqual("http://127.0.0.1:8080/mcp", config.url)

    async def test_pool_reconciles_watch_updates_and_closes_removed_clients(self):
        first = instance()
        second = instance(port=8081)
        consumer = FakeConsumer([first])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()), client_factory=FakeClient,
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            self.assertEqual(1, len(pool.clients))
            original = pool.clients[0]
            consumer.instances = [second]
            await pool.refresh()
            self.assertEqual(1, len(pool.clients))
            self.assertTrue(original.closed)
            self.assertEqual(8081, pool.clients[0].kwargs["port"])
            await pool.close()
            self.assertTrue(pool.clients == ())
            self.assertTrue(consumer.watch_calls)

    async def test_pool_applies_resolver_protocol_version_filter(self):
        compatible = instance(port=8080, protocol_versions="2024-11-05,2025-06-18")
        incompatible = instance(port=8081, protocol_versions="2024-11-05")
        consumer = FakeConsumer([incompatible, compatible])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=FakeClient,
                protocol_version="2025-06-18",
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            self.assertEqual([8080], [client.kwargs["port"] for client in pool.clients])
            await pool.close()

    async def test_pool_updates_contract_in_place_and_rebuilds_on_version_change(self):
        first = instance(version="server-v1")
        consumer = FakeConsumer([first], ServiceContract("default", "search-mcp"))
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=FakeClient,
                filter_contract=True,
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp")
            await pool.start()
            original = pool.clients[0]
            self.assertIsNone(original.kwargs["disable_tools"])

            consumer.contract = ServiceContract(
                "default",
                "search-mcp",
                revision="contract-v2",
                service_features=[
                    ServiceFeature(
                        ServiceFeatureType.MCP_TOOL,
                        "dangerous_tool",
                        status=ServiceFeatureStatus.DISABLED,
                    )
                ],
            )
            await pool.refresh()
            contract_filtered = pool.clients[0]
            self.assertIs(original, contract_filtered)
            self.assertFalse(original.closed)
            self.assertEqual(["dangerous_tool"], contract_filtered.disable_tools)

            consumer.instances = [instance(version="server-v2")]
            await pool.refresh()
            versioned = pool.clients[0]
            self.assertTrue(contract_filtered.closed)
            self.assertEqual("server-v2", consumer.contract_calls[-1].version)
            self.assertIsNot(versioned, contract_filtered)
            await pool.close()

    async def test_pool_start_skips_unconnectable_replica_and_keeps_healthy_ones(self):
        first = instance(port=8080, protocol="mcp-sse")
        second = instance(port=8081, protocol="mcp-sse")
        consumer = FakeConsumer([first, second])
        created = []

        def factory(**kwargs):
            if kwargs["port"] == 8081:
                raise RuntimeError("connect failed")
            client = FakeClient(**kwargs)
            created.append(client)
            return client

        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=factory,
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            self.assertEqual([8080], [client.kwargs["port"] for client in pool.clients])
            self.assertFalse(consumer.watches[0].closed)
            self.assertTrue(created[0].connected)
            await pool.close()
        self.assertEqual((), pool.clients)
        self.assertTrue(created[0].closed)
        self.assertTrue(consumer.watches[0].closed)

    async def test_pool_start_fails_when_every_replica_is_unconnectable(self):
        consumer = FakeConsumer([instance(port=8080, protocol="mcp-sse")])

        def factory(**kwargs):
            raise RuntimeError("connect failed")

        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=factory,
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            with pytest.raises(RuntimeError, match="connect failed"):
                await pool.start()
        self.assertEqual((), pool.clients)
        self.assertTrue(consumer.watches[0].closed)

    async def test_pool_start_cancellation_closes_connected_clients_and_watch(self):
        first = instance(port=8080, protocol="mcp-sse")
        second = instance(port=8081, protocol="mcp-sse")
        consumer = FakeConsumer([first, second])
        started = asyncio.Event()
        release = asyncio.Event()
        created = []

        class BlockingClient(FakeClient):
            async def connect(self):
                self.connected = True
                if self.kwargs["port"] == 8081:
                    started.set()
                    await release.wait()

        def factory(**kwargs):
            client = BlockingClient(**kwargs)
            created.append(client)
            return client

        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=factory,
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            task = asyncio.create_task(pool.start())
            await started.wait()
            task.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual((), pool.clients)
        self.assertTrue(all(client.closed for client in created))
        self.assertTrue(consumer.watches[0].closed)

    async def test_pool_close_cancellation_completes_watch_and_client_cleanup(self):
        started = asyncio.Event()
        release = asyncio.Event()

        class BlockingUnwatchConsumer(FakeConsumer):
            async def async_unwatch_service(self, watch):
                started.set()
                await release.wait()
                await watch.close()

        consumer = BlockingUnwatchConsumer([instance(protocol="mcp-sse")])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()), client_factory=FakeClient,
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            client = pool.clients[0]
            closing = asyncio.create_task(pool.close())
            await started.wait()
            closing.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await closing

        self.assertTrue(consumer.watches[0].closed)
        self.assertTrue(client.closed)
        self.assertEqual((), pool.clients)
        await pool.close()

    async def test_pool_close_waits_for_manual_refresh_and_closes_new_client(self):
        first = instance(port=8080, protocol="mcp-sse")
        second = instance(port=8081, protocol="mcp-sse")
        consumer = FakeConsumer([first])
        started = asyncio.Event()
        release = asyncio.Event()

        class BlockingConnectClient(FakeClient):
            async def connect(self):
                self.connected = True
                if self.kwargs["port"] == 8081:
                    started.set()
                    await release.wait()

        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()), client_factory=BlockingConnectClient,
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            consumer.instances = [second]
            refreshing = asyncio.create_task(pool.refresh())
            await started.wait()

            closing = asyncio.create_task(pool.close())
            await asyncio.sleep(0)
            self.assertFalse(closing.done())
            release.set()
            await refreshing
            await closing

        self.assertEqual((), pool.clients)
        self.assertTrue(consumer.watches[0].closed)

    async def test_native_client_wraps_tool_call_metrics(self):
        reporter = FakeReporter()
        client = PolarisMCPClient(
            name="search_mcp",
            is_stateful=False,
            mcp_config=HttpMCPConfig(url="http://127.0.0.1:8080/mcp"),
            reporter=reporter,
            service="search-mcp",
            host="127.0.0.1",
            port=8080,
        )

        class Tool:
            async def call(self, **kwargs):
                return kwargs

        tool = Tool()
        async def get_tool(_self, name):
            return tool

        with patch.object(MCPClient, "get_tool", get_tool):
            wrapped = await client.get_tool("search")
            result = await wrapped.call(query="hello")
        self.assertEqual({"query": "hello"}, result)
        self.assertEqual("tools/call", reporter.calls[0]["method"])
        self.assertEqual("search", reporter.calls[0]["tool_name"])
        self.assertEqual("mcp", reporter.calls[0]["instance_type"])
        self.assertEqual(0, reporter.calls[0]["ret_code"])
        self.assertTrue(reporter.calls[0]["success"])

    async def test_native_client_reports_streaming_tool_after_final_chunk(self):
        reporter = FakeReporter()
        client = PolarisMCPClient(
            name="search_mcp",
            is_stateful=False,
            mcp_config=HttpMCPConfig(url="http://127.0.0.1:8080/mcp"),
            reporter=reporter,
            service="search-mcp",
            host="127.0.0.1",
            port=8080,
        )

        class Tool:
            async def call(self, **kwargs):
                async def stream():
                    yield types.SimpleNamespace(
                        state=ToolResultState.RUNNING,
                        is_last=False,
                    )
                    yield types.SimpleNamespace(
                        state=ToolResultState.ERROR,
                        is_last=True,
                    )

                return stream()

        tool = Tool()

        async def get_tool(_self, name):
            return tool

        with patch.object(MCPClient, "get_tool", get_tool):
            wrapped = await client.get_tool("search")
            stream = await wrapped.call(query="hello")
            self.assertEqual([], reporter.calls)
            chunks = [chunk async for chunk in stream]
        self.assertEqual(2, len(chunks))
        self.assertEqual(1, len(reporter.calls))
        self.assertFalse(reporter.calls[0]["success"])
        self.assertEqual(-1, reporter.calls[0]["ret_code"])

    async def test_native_client_reports_streaming_tool_success_after_iteration(self):
        reporter = FakeReporter()
        client = PolarisMCPClient(
            name="search_mcp",
            is_stateful=False,
            mcp_config=HttpMCPConfig(url="http://127.0.0.1:8080/mcp"),
            reporter=reporter,
            service="search-mcp",
            host="127.0.0.1",
            port=8080,
        )

        class Tool:
            async def call(self, **kwargs):
                async def stream():
                    yield types.SimpleNamespace(
                        state=ToolResultState.RUNNING,
                        is_last=True,
                    )

                return stream()

        tool = Tool()

        async def get_tool(_self, name):
            return tool

        with patch.object(MCPClient, "get_tool", get_tool):
            wrapped = await client.get_tool("search")
            stream = await wrapped.call(query="hello")
            self.assertEqual([], reporter.calls)
            [chunk async for chunk in stream]
        self.assertEqual(1, len(reporter.calls))
        self.assertTrue(reporter.calls[0]["success"])

    async def test_native_client_reports_streaming_tool_exception(self):
        reporter = FakeReporter()
        client = PolarisMCPClient(
            name="search_mcp",
            is_stateful=False,
            mcp_config=HttpMCPConfig(url="http://127.0.0.1:8080/mcp"),
            reporter=reporter,
            service="search-mcp",
            host="127.0.0.1",
            port=8080,
        )

        class Tool:
            async def call(self, **kwargs):
                async def stream():
                    yield types.SimpleNamespace(
                        state=ToolResultState.RUNNING,
                        is_last=False,
                    )
                    raise TimeoutError("timed out")

                return stream()

        tool = Tool()

        async def get_tool(_self, name):
            return tool

        with patch.object(MCPClient, "get_tool", get_tool):
            wrapped = await client.get_tool("search")
            stream = await wrapped.call(query="hello")
            with self.assertRaisesRegex(TimeoutError, "timed out"):
                [chunk async for chunk in stream]
        self.assertEqual(1, len(reporter.calls))
        self.assertFalse(reporter.calls[0]["success"])
        self.assertTrue(reporter.calls[0]["timeout"])

    async def test_native_client_closes_underlying_stream_when_consumer_closes(self):
        reporter = FakeReporter()
        client = PolarisMCPClient(
            name="search_mcp",
            is_stateful=False,
            mcp_config=HttpMCPConfig(url="http://127.0.0.1:8080/mcp"),
            reporter=reporter,
            service="search-mcp",
            host="127.0.0.1",
            port=8080,
        )
        underlying_closed = asyncio.Event()

        class Tool:
            async def call(self, **kwargs):
                async def stream():
                    try:
                        yield types.SimpleNamespace(
                            state=ToolResultState.RUNNING,
                            is_last=False,
                        )
                        yield types.SimpleNamespace(
                            state=ToolResultState.SUCCESS,
                            is_last=True,
                        )
                    finally:
                        underlying_closed.set()

                return stream()

        tool = Tool()

        async def get_tool(_self, name):
            return tool

        with patch.object(MCPClient, "get_tool", get_tool):
            wrapped = await client.get_tool("search")
            stream = await wrapped.call(query="hello")
            first = await stream.__anext__()
            self.assertFalse(first.is_last)
            await stream.aclose()

        self.assertTrue(underlying_closed.is_set())
        self.assertEqual(1, len(reporter.calls))
        self.assertFalse(reporter.calls[0]["success"])

    async def test_native_client_releases_an_unstarted_stream_reference(self):
        reporter = FakeReporter()
        client = PolarisMCPClient(
            name="search_mcp",
            is_stateful=False,
            mcp_config=HttpMCPConfig(url="http://127.0.0.1:8080/mcp"),
            reporter=reporter,
            service="search-mcp",
            host="127.0.0.1",
            port=8080,
        )

        class Tool:
            async def call(self, **kwargs):
                async def stream():
                    yield types.SimpleNamespace(
                        state=ToolResultState.SUCCESS,
                        is_last=True,
                    )

                return stream()

        tool = Tool()

        async def get_tool(_self, name):
            return tool

        with patch.object(MCPClient, "get_tool", get_tool):
            wrapped = await client.get_tool("search")
            stream = await wrapped.call(query="hello")
            self.assertIsInstance(stream, AsyncGenerator)
            self.assertEqual(1, client._polaris_calls)
            await stream.aclose()

        self.assertEqual(0, client._polaris_calls)
        self.assertEqual(1, len(reporter.calls))
        self.assertFalse(reporter.calls[0]["success"])

    async def _streaming_pool(self, tool):
        physical = PolarisMCPClient(
            name="search_mcp",
            is_stateful=False,
            mcp_config=HttpMCPConfig(url="http://127.0.0.1:8080/mcp"),
            reporter=FakeReporter(),
            service="search-mcp",
            host="127.0.0.1",
            port=8080,
            stream_progress=True,
        )
        resolver = PolarisMCPResolver(
            FakeContext(FakeEngine()), filter_contract=False,
        )
        resolver.consumer = FakeConsumer([instance()])

        async def client_for_instance(*args, **kwargs):
            return physical

        resolver.async_client_for_instance = client_for_instance
        pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)

        async def get_tool(_self, name):
            return tool

        async def list_all_raw_tools(_self):
            return [tool]

        get_tool_patch = patch.object(MCPClient, "get_tool", get_tool)
        list_tools_patch = patch.object(
            PolarisMCPClient, "list_all_raw_tools", list_all_raw_tools,
        )
        get_tool_patch.start()
        list_tools_patch.start()
        self.addCleanup(get_tool_patch.stop)
        self.addCleanup(list_tools_patch.stop)
        await pool.start()
        client = pool.toolkit_client()
        tools = await client.list_tools()
        return physical, pool, client, tools[0]

    async def test_toolkit_stream_is_a_native_async_generator(self):
        class Tool:
            name = "echo"
            description = "echo"
            input_schema = {"type": "object", "properties": {"query": {"type": "string"}}}
            output_schema = None
            annotations = None

            async def call(self, **kwargs):
                async def stream():
                    yield ToolChunk(
                        content=[TextBlock(text=kwargs["query"])],
                        state=ToolResultState.SUCCESS,
                        is_last=True,
                    )

                return stream()

        physical, pool, client, _ = await self._streaming_pool(Tool())
        self.addAsyncCleanup(pool.close)
        toolkit = Toolkit(mcps=[client])
        call = ToolCallBlock(
            id="call-1",
            name="mcp__search-mcp__echo",
            input=json.dumps({"query": "hello"}),
        )

        chunks = [chunk async for chunk in toolkit.call_tool(call, AgentState())]

        self.assertEqual("hello", chunks[0].content[0].text)
        self.assertEqual(ToolResultState.SUCCESS, chunks[-1].state)
        self.assertEqual(0, physical._polaris_calls)
        self.assertEqual(0, client._active_calls)

    async def test_toolkit_stream_releases_before_the_first_chunk(self):
        class Tool:
            name = "echo"
            description = "echo"
            input_schema = {"type": "object", "properties": {}}
            output_schema = None
            annotations = None

            async def call(self, **kwargs):
                async def stream():
                    yield ToolChunk(
                        content=[TextBlock(text="unused")],
                        state=ToolResultState.SUCCESS,
                        is_last=True,
                    )

                return stream()

        physical, pool, client, tool = await self._streaming_pool(Tool())
        self.addAsyncCleanup(pool.close)

        stream = await tool.call(query="hello")

        self.assertIsInstance(stream, AsyncGenerator)
        self.assertEqual(1, physical._polaris_calls)
        self.assertEqual(0, client._active_calls)
        await stream.aclose()
        self.assertEqual(0, physical._polaris_calls)
        self.assertEqual(0, client._active_calls)

    async def test_toolkit_client_switches_compatible_replica_and_keeps_tools(self):
        first = FakeReplica("i-1", [FakeTool("echo")])
        second = FakeReplica("i-2", [FakeTool("echo")])
        first_instance = instance()
        second_instance = instance(port=8081)
        replicas = {
            first_instance.get_id(): first,
            second_instance.get_id(): second,
        }
        consumer = FakeConsumer([first_instance])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=lambda **kwargs: replicas[kwargs["instance_id"]],
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            client = pool.toolkit_client()
            client.metrics = PolarisAIMetrics()
            tools = await client.list_tools()
            self.assertEqual(["mcp__search-mcp__echo"], [tool.name for tool in tools])
            stable_tool = tools[0]

            consumer.instances = [second_instance]
            await pool.refresh()
            switched = await client.list_tools()

            self.assertIs(stable_tool, switched[0])
            self.assertEqual("i-2", client.selected_instance_id)
            self.assertEqual(
                {("mcp_replica_switch_total", (("service", "search-mcp"),)): 1},
                client.metrics.snapshot(),
            )
            await stable_tool.call(query="hello")
            self.assertEqual(1, second.tools[0].calls)
            await client.close()
            await pool.close()

    async def test_toolkit_client_rejects_incompatible_replica(self):
        baseline = FakeReplica("i-1", [FakeTool("echo")])
        changed = FakeReplica(
            "i-2",
            [FakeTool("echo", input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
            })],
        )
        first_instance = instance()
        second_instance = instance(port=8081)
        replicas = {
            first_instance.get_id(): baseline,
            second_instance.get_id(): changed,
        }
        consumer = FakeConsumer([first_instance])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=lambda **kwargs: replicas[kwargs["instance_id"]],
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            client = pool.toolkit_client()
            original = (await client.list_tools())[0]

            consumer.instances = [second_instance]
            await pool.refresh()
            with self.assertRaises(IncompatibleMCPToolsError):
                await client.list_tools()

            self.assertIs(original, client.tools[0])
            self.assertFalse(changed.closed)
            await client.close()
            await pool.close()

    async def test_toolkit_client_keeps_retired_connection_for_inflight_call(self):
        blocking = FakeTool("echo")
        blocking.started = asyncio.Event()
        blocking.release = asyncio.Event()
        first = FakeReplica("i-1", [blocking])
        second = FakeReplica("i-2", [FakeTool("echo")])
        first_instance = instance()
        second_instance = instance(port=8081)
        replicas = {
            first_instance.get_id(): first,
            second_instance.get_id(): second,
        }
        consumer = FakeConsumer([first_instance])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=lambda **kwargs: replicas[kwargs["instance_id"]],
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            client = pool.toolkit_client()
            tool = (await client.list_tools())[0]
            call = asyncio.create_task(tool.call(query="hello"))
            await asyncio.wait_for(blocking.started.wait(), 2)

            consumer.instances = [second_instance]
            await pool.refresh()
            self.assertFalse(first.closed)
            self.assertTrue(first._polaris_retired)

            blocking.release.set()
            self.assertEqual("result", await call)
            self.assertTrue(first.closed)
            self.assertEqual("i-2", client.selected_instance_id)
            await client.close()
            await pool.close()

    async def test_tool_signature_ignores_object_key_order_and_rejects_duplicates(self):
        from polaris_ai.agentscope.mcp import tool_signature

        first = FakeTool("echo", input_schema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
        })
        reordered = FakeTool("echo", input_schema={
            "properties": {"query": {"type": "string"}},
            "type": "object",
        })
        self.assertEqual(
            tool_signature([first]),
            tool_signature([reordered]),
        )
        with self.assertRaisesRegex(IncompatibleMCPToolsError, "Duplicate"):
            tool_signature([first, first])

    async def test_toolkit_client_release_waits_for_last_reference(self):
        first = FakeReplica("i-1", [FakeTool("echo")])
        replicas = {instance().get_id(): first}
        consumer = FakeConsumer([instance()])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=lambda **kwargs: replicas[kwargs["instance_id"]],
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            client = pool.toolkit_client()
            client.retain()

            await client.close()
            self.assertFalse(client._closed)
            await client.release()
            self.assertTrue(client._closed)
            await pool.close()
            self.assertTrue(pool._closed)

    async def test_toolkit_client_recycles_idle_connections_and_rediscovers(self):
        first = FakeReplica("i-1", [FakeTool("echo")])
        replicas = {instance().get_id(): first}
        consumer = FakeConsumer([instance()])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=lambda **kwargs: replicas[kwargs["instance_id"]],
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            client = pool.toolkit_client()
            tool = (await client.list_tools())[0]

            self.assertFalse(await client.recycle_idle(60))
            client._last_access = time.monotonic() - 60
            self.assertTrue(await client.recycle_idle(30))
            self.assertEqual((), pool.clients)
            self.assertTrue(first.closed)

            tools = await client.list_tools()
            self.assertIs(tool, tools[0])
            self.assertEqual(1, len(pool.clients))
            await client.close()

    async def test_stdio_client_startup_timeout_and_close_are_owned(self):
        client = PolarisStdioMCPClient(
            name="local",
            command=sys.executable,
            args=["-c", "import time; time.sleep(10)"],
            startup_timeout=0.2,
        )
        with self.assertRaises(asyncio.TimeoutError):
            await client.connect()
        with self.assertRaises(RuntimeError):
            await client.list_tools()
        await client.close()

    async def test_stdio_wrapper_exposes_connection_state_to_toolkit(self):
        server = (
            "from mcp.server import MCPServer\n"
            "server = MCPServer('stdio')\n"
            "@server.tool()\n"
            "async def echo(text: str) -> str:\n"
            "    return text\n"
            "server.run('stdio')\n"
        )
        client = PolarisStdioMCPClient(
            name="local",
            command=sys.executable,
            args=["-c", server],
            startup_timeout=10,
        )
        await client.connect()
        try:
            self.assertTrue(client.is_connected)
            toolkit = Toolkit(mcps=[client])
            self.assertEqual([client], toolkit.tool_groups[0].mcps)
        finally:
            await client.close()
        self.assertFalse(client.is_connected)

    async def test_tool_call_failure_invalidates_replica_and_reconnects(self):
        class FailingTool(FakeTool):
            async def call(self, **kwargs):
                raise OSError("connection reset")

        first = FakeReplica("i-1", [FailingTool("echo")])
        replicas = {instance().get_id(): first}
        consumer = FakeConsumer([instance()])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=lambda **kwargs: replicas[kwargs["instance_id"]],
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            client = pool.toolkit_client()
            tool = (await client.list_tools())[0]

            with self.assertRaises(OSError):
                await tool.call(query="hello")
            self.assertEqual((), pool.clients)
            self.assertTrue(first.closed)

            second = FakeReplica("i-1", [FakeTool("echo")])
            replicas[instance().get_id()] = second
            tools = await client.list_tools()
            self.assertIs(tool, tools[0])
            self.assertEqual("result", await tool.call(query="hello"))
            await client.close()

    async def test_toolkit_client_hides_and_refuses_contract_disabled_tools(self):
        first = FakeReplica("i-1", [FakeTool("echo"), FakeTool("secret")])
        filtered = FakeReplica(
            "i-2", [FakeTool("echo"), FakeTool("secret")], disable_tools=["secret"],
        )
        first_instance = instance()
        second_instance = instance(port=8081)
        replicas = {
            first_instance.get_id(): first,
            second_instance.get_id(): filtered,
        }
        consumer = FakeConsumer(
            [first_instance], ServiceContract("default", "search-mcp"),
        )
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=lambda **kwargs: replicas[kwargs["instance_id"]],
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp")
            await pool.start()
            client = pool.toolkit_client()
            tools = await client.list_tools()
            self.assertEqual(
                ["mcp__search-mcp__echo", "mcp__search-mcp__secret"],
                [tool.name for tool in tools],
            )
            secret = tools[1]

            consumer.contract = ServiceContract(
                "default",
                "search-mcp",
                revision="contract-v2",
                service_features=[
                    ServiceFeature(
                        ServiceFeatureType.MCP_TOOL,
                        "secret",
                        status=ServiceFeatureStatus.DISABLED,
                    )
                ],
            )
            consumer.instances = [second_instance]
            await pool.refresh()
            published = [tool.name for tool in await client.list_tools()]
            self.assertEqual(["mcp__search-mcp__echo"], published)
            # The Toolkit still holds the previously published Tool object.
            with self.assertRaisesRegex(ValueError, "disabled"):
                await secret.call(query="hello")
            with self.assertRaisesRegex(ValueError, "disabled"):
                await client.call_tool("secret", {"query": "hello"})
            self.assertEqual(0, filtered.tools[1].calls)
            self.assertEqual(1, len(pool.clients))
            await client.close()
            await pool.close()

    async def test_toolkit_observes_contract_only_changes_and_keeps_filter_on_error(self):
        consumer = FakeConsumer([instance()], disabled_contract())
        replica = FakeReplica("i-1", [FakeTool("echo"), FakeTool("secret")])
        resolver = PolarisMCPResolver(
            FakeContext(FakeEngine()), client_factory=lambda **kwargs: replica,
        )
        resolver.consumer = consumer
        pool = PolarisMCPClientPool(resolver, "search-mcp")
        await pool.start()
        self.addAsyncCleanup(pool.close)
        client = pool.toolkit_client()
        toolkit = Toolkit(mcps=[client])
        secret = await toolkit.get_tool("mcp__search-mcp__secret")
        self.assertIsNotNone(secret)

        # No instance changed. A previously returned Tool must still consult
        # the contract before dispatch, even without another tools/list.
        consumer.contract = disabled_contract("secret")
        with self.assertRaisesRegex(ValueError, "disabled"):
            await secret.call(query="hello")
        consumer.contract = TimeoutError("contract unavailable")
        self.assertIsNone(await toolkit.get_tool("mcp__search-mcp__secret"))
        with self.assertRaisesRegex(ValueError, "disabled"):
            await secret.check_permissions()
        with self.assertRaisesRegex(ValueError, "disabled"):
            await secret.call(query="hello")
        self.assertEqual(0, replica.tools[1].calls)
        self.assertIs(replica, pool.clients[0])
        self.assertFalse(replica.closed)

        consumer.contract = disabled_contract()
        self.assertIsNotNone(await toolkit.get_tool("mcp__search-mcp__secret"))
        self.assertEqual("result", await secret.call(query="hello"))
        self.assertEqual(1, replica.tools[1].calls)

    async def test_removing_the_last_replica_does_not_deadlock_toolkit_close(self):
        first = FakeReplica("i-1", [FakeTool("echo")])
        replicas = {instance().get_id(): first}
        consumer = FakeConsumer([instance()])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=lambda **kwargs: replicas[kwargs["instance_id"]],
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            client = pool.toolkit_client()
            await client.list_tools()

            consumer.instances = []
            await asyncio.wait_for(pool.refresh(), 2)
            self.assertEqual((), pool.clients)
            self.assertTrue(first.closed)
            self.assertIsNone(client._current)
            with self.assertRaises(LookupError):
                await asyncio.wait_for(client.list_tools(), 2)
            await asyncio.wait_for(client.close(), 2)
            await asyncio.wait_for(pool.close(), 2)

    async def test_native_connection_closed_error_retires_the_replica(self):
        from mcp.shared.exceptions import MCPError
        from mcp_types import CONNECTION_CLOSED

        class ClosedTool(FakeTool):
            async def call(self, **kwargs):
                raise MCPError(code=CONNECTION_CLOSED, message="Connection closed")

        first = FakeReplica("i-1", [ClosedTool("echo")])
        replicas = {instance().get_id(): first}
        consumer = FakeConsumer([instance()])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=lambda **kwargs: replicas[kwargs["instance_id"]],
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            client = pool.toolkit_client()
            tool = (await client.list_tools())[0]

            with self.assertRaises(MCPError):
                await tool.call(query="hello")
            self.assertEqual((), pool.clients)
            self.assertTrue(first.closed)

            second = FakeReplica("i-1", [FakeTool("echo")])
            replicas[instance().get_id()] = second
            self.assertEqual("result", await tool.call(query="hello"))
            await client.close()

    async def test_native_http_transport_error_switches_next_call_without_replay(self):
        for stream_progress in (False, True):
            with self.subTest(stream_progress=stream_progress):
                await self._verify_native_http_failover(stream_progress)

    async def _verify_native_http_failover(self, stream_progress):
        server = MCPServer("search-mcp")
        executed = []

        @server.tool()
        async def echo(text: str) -> str:
            executed.append(text)
            return text

        app = server.streamable_http_app(
            streamable_http_path="/mcp", stateless_http=True, host="127.0.0.1",
        )
        transport = httpx2.ASGITransport(app=app)
        attempted = []

        async def serve(request):
            if request.method == "POST":
                body = json.loads(request.content)
                if body.get("method") == "tools/call":
                    attempted.append(request.url.port)
                    if request.url.port == 8080:
                        raise httpx2.ConnectError("offline replica", request=request)
            return await transport.handle_async_request(request)

        def create_http_client(*, headers, timeout):
            return httpx2.AsyncClient(
                headers=headers, timeout=timeout, transport=httpx2.MockTransport(serve),
            )

        consumer = FakeConsumer([instance(port=8080), instance(port=8081)])
        resolver = PolarisMCPResolver(
            FakeContext(FakeEngine()), filter_contract=False,
            client_factory=lambda **kwargs: PolarisMCPClient(
                **kwargs, stream_progress=stream_progress,
            ),
        )
        resolver.consumer = consumer
        with patch("agentscope.mcp._mcp_client.create_mcp_http_client", create_http_client):
            async with server.session_manager.run():
                async with PolarisMCPClientPool(resolver, "search-mcp") as pool:
                    client = pool.toolkit_client()
                    tool = (await client.list_tools())[0]
                    with self.assertRaises(ExceptionGroup):
                        result = await tool.call(text="never replay")
                        if stream_progress:
                            _ = [chunk async for chunk in result]
                    self.assertEqual([8080], attempted)
                    self.assertEqual([], executed)
                    self.assertEqual(1, len(pool.clients))
                    result = await tool.call(text="next call")
                    if stream_progress:
                        result = [chunk async for chunk in result][-1]
                    self.assertNotEqual(ToolResultState.ERROR, result.state)
                    self.assertEqual([8080, 8081], attempted)
                    self.assertEqual(["next call"], executed)

    async def test_native_mcp_business_error_keeps_the_replica(self):
        from mcp.shared.exceptions import MCPError

        class RejectedTool(FakeTool):
            async def call(self, **kwargs):
                raise MCPError(code=-32601, message="Method not found")

        first = FakeReplica("i-1", [RejectedTool("echo")])
        replicas = {instance().get_id(): first}
        consumer = FakeConsumer([instance()])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=lambda **kwargs: replicas[kwargs["instance_id"]],
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            client = pool.toolkit_client()
            tool = (await client.list_tools())[0]

            with self.assertRaises(MCPError):
                await tool.call(query="hello")
            self.assertEqual(1, len(pool.clients))
            self.assertFalse(first.closed)
            self.assertIs(first, client._current)
            await client.close()
            await pool.close()

    async def test_idle_recycle_pauses_watch_driven_reconnects(self):
        first = FakeReplica("i-1", [FakeTool("echo")])
        replicas = {instance().get_id(): first}
        consumer = FakeConsumer([instance()])
        with patch("polaris_ai.agentscope.mcp.ConsumerAPI", return_value=consumer):
            resolver = PolarisMCPResolver(
                FakeContext(FakeEngine()),
                client_factory=lambda **kwargs: replicas[kwargs["instance_id"]],
            )
            pool = PolarisMCPClientPool(resolver, "search-mcp", filter_contract=False)
            await pool.start()
            client = pool.toolkit_client()
            await client.list_tools()
            client._last_access = time.monotonic() - 60
            self.assertTrue(await client.recycle_idle(30))
            self.assertEqual((), pool.clients)
            self.assertTrue(consumer.watches[0].closed)

            _request, listener = consumer.watch_calls[0]
            listener(None)
            await asyncio.sleep(0.2)
            self.assertEqual((), pool.clients)
            self.assertTrue(first.closed)

            tools = await client.list_tools()
            self.assertEqual(["mcp__search-mcp__echo"], [tool.name for tool in tools])
            self.assertEqual(1, len(pool.clients))
            self.assertEqual(2, len(consumer.watches))
            self.assertFalse(consumer.watches[1].closed)
            await client.close()
            await pool.close()

    async def test_watch_refresh_queued_during_unwatch_does_not_resume_idle_pool(self):
        first = FakeReplica("i-1", [FakeTool("echo")])
        unwatching, release, queued, finished = (asyncio.Event() for _ in range(4))

        class SlowUnwatch(FakeConsumer):
            async def async_unwatch_service(self, watch):
                if watch is self.watches[0]:
                    unwatching.set()
                    await release.wait()
                await super().async_unwatch_service(watch)

        consumer = SlowUnwatch([instance()])
        resolver = PolarisMCPResolver(
            FakeContext(FakeEngine()), client_factory=lambda **kwargs: first, filter_contract=False,
        )
        resolver.consumer = consumer
        pool = PolarisMCPClientPool(resolver, "search-mcp")
        await pool.start()
        self.addAsyncCleanup(pool.close)
        client = pool.toolkit_client()
        await client.list_tools()
        client._last_access -= 60
        refresh = pool._refresh

        async def watched_refresh(**kwargs):
            queued.set()
            await refresh(**kwargs)
            finished.set()

        with patch.object(pool, "_refresh", side_effect=watched_refresh):
            recycling = asyncio.create_task(client.recycle_idle(30))
            try:
                await asyncio.wait_for(unwatching.wait(), 2)
                consumer.watch_calls[0][1](None)
                await asyncio.wait_for(queued.wait(), 2)
            finally:
                release.set()
                self.assertTrue(await asyncio.wait_for(recycling, 2))
            await asyncio.wait_for(finished.wait(), 2)

        self.assertTrue(first.closed)
        self.assertTrue(consumer.watches[0].closed)
        self.assertEqual((), pool.clients)
        self.assertEqual(1, len(consumer.watches))

    async def test_runtime_closes_pool_and_watch_despite_retained_toolkit_reference(self):
        replica = FakeReplica("i-1", [FakeTool("echo")])
        context = FakeContext(FakeEngine())
        consumer = FakeConsumer([instance()])
        runtime = PolarisAgentRuntime(PolarisAgentConfig(
            a2a=PolarisA2AConfig(enabled=False),
            skill=PolarisSkillConfig(enabled=False),
            mcp=PolarisMCPConfig(enabled=True),
        ), sdk_context=context)
        self.addAsyncCleanup(runtime.async_close)
        runtime.mcp_resolver.consumer = consumer
        runtime.mcp_resolver.client_factory = lambda **kwargs: replica
        client = await runtime.create_mcp_client("search-mcp")
        client.retain()
        client.retain()
        await client.release()
        self.assertFalse(consumer.watches[0].closed)
        self.assertIsNotNone(await client.get_tool("echo"))

        await runtime.async_close()
        self.assertTrue(consumer.watches[0].closed)
        self.assertTrue(replica.closed)
        self.assertFalse(context.is_destroy())
        with self.assertRaisesRegex(RuntimeError, "closed"):
            await client.list_tools()
        await client.release()

    @staticmethod
    async def _wait_for_file(path):
        for _ in range(200):
            if os.path.exists(path):
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"{path} was not created")

    @staticmethod
    async def _wait_for_exit(pid):
        for _ in range(200):
            if not psutil.pid_exists(pid):
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"stdio server {pid} is still running")

    async def test_stdio_close_during_startup_terminates_the_subprocess(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        pid_file = os.path.join(directory, "server.pid")
        server = (
            "import os, time\n"
            f"open({pid_file!r}, 'w').write(str(os.getpid()))\n"
            "time.sleep(30)\n"
        )
        client = PolarisStdioMCPClient(
            name="slow",
            command=sys.executable,
            args=["-c", server],
            startup_timeout=30,
        )
        connecting = asyncio.create_task(client.connect())
        await asyncio.wait_for(self._wait_for_file(pid_file), 10)
        pid = int(Path(pid_file).read_text())
        self.assertFalse(client._client.is_connected)

        await asyncio.wait_for(client.close(), 10)
        with self.assertRaises(asyncio.CancelledError):
            await connecting
        await asyncio.wait_for(self._wait_for_exit(pid), 10)
