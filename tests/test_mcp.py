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
import sys
import time
import types
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import pytest

pytest.importorskip("agentscope.mcp")

from agentscope.mcp import HttpMCPConfig, MCPClient
from agentscope.message import ToolResultState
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
    PolarisMCPClientPool,
    PolarisMCPResolver,
)
from polaris_ai.agentscope.mcp import PolarisMCPClient
from polaris_ai.agentscope.mcp import PolarisStdioMCPClient
from tests._support import FakeContext, FakeEngine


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

    def __init__(self, instance_id, tools):
        self._polaris_instance_id = instance_id
        self._polaris_calls = 0
        self._polaris_retired = False
        self.tools = list(tools)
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


class MCPTests(IsolatedAsyncioTestCase):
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

    async def test_pool_refreshes_same_endpoint_for_contract_and_version_changes(self):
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
            self.assertTrue(original.closed)
            self.assertEqual(["dangerous_tool"], contract_filtered.kwargs["disable_tools"])

            consumer.instances = [instance(version="server-v2")]
            await pool.refresh()
            versioned = pool.clients[0]
            self.assertTrue(contract_filtered.closed)
            self.assertEqual("server-v2", consumer.contract_calls[-1].version)
            self.assertIsNot(versioned, contract_filtered)
            await pool.close()

    async def test_pool_start_rolls_back_connected_clients_when_later_client_fails(self):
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
            with pytest.raises(RuntimeError, match="connect failed"):
                await pool.start()
        self.assertEqual((), pool.clients)
        self.assertTrue(created[0].connected)
        self.assertTrue(created[0].closed)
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
        self.assertEqual("search", reporter.calls[0]["method"])
        self.assertEqual("mcp", reporter.calls[0]["instance_type"])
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
            tools = await client.list_tools()
            self.assertEqual(["mcp__search-mcp__echo"], [tool.name for tool in tools])
            stable_tool = tools[0]

            consumer.instances = [second_instance]
            await pool.refresh()
            switched = await client.list_tools()

            self.assertIs(stable_tool, switched[0])
            self.assertEqual("i-2", client.selected_instance_id)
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
