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

"""Unit and end-to-end coverage for MCP / A2A call monitoring."""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

import httpx
import httpx2
from a2a.types import SendMessageResponse, StreamResponse, TaskState
from agentscope.mcp import HttpMCPConfig
from agentscope.message import ToolResultState, UserMsg
from mcp.server.mcpserver import MCPServer

from polaris.pkg.model.service import InstanceType, RetStatus

from polaris_ai.a2a.observation import (
    A2ACallObservation,
    A2ACompletionInterceptor,
    A2AObservingTransport,
    bind_a2a_observation,
    classify_a2a_call,
    classify_a2a_request,
    normalize_task_state,
    reset_a2a_observation,
)
from polaris_ai.agentscope.a2a import PolarisA2AAgent
from polaris_ai.agentscope.mcp import PolarisMCPClient
from polaris_ai.agentscope.mcp_observation import (
    MCPCallObservation,
    ToolCallObservingTransport,
    bind_mcp_observation,
    reset_mcp_observation,
)
from polaris_ai.metrics import PolarisCallReporter, close_reporter_sync
from polaris_ai.monitoring import (
    ToolLabelLimiter,
    is_timeout_error,
    require_v2_monitoring_support,
    ret_code_for_status,
)
from tests.test_a2a_agent import FakeResolver, native_card, resolved


class SyncConsumer:
    def __init__(self):
        self.results = []

    def sync_update_service_call_result(self, result):
        self.results.append(result)


class CollectingReporter:
    def __init__(self):
        self.calls = []

    async def report(self, **kwargs):
        self.calls.append(kwargs)


class BlockingConsumer:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.results = []

    def sync_update_service_call_result(self, result):
        self.started.set()
        self.release.wait(2)
        self.results.append(result)


class FailingConsumer:
    def sync_update_service_call_result(self, result):
        raise RuntimeError("sdk down")


class AsyncOnlyConsumer:
    def __init__(self):
        self.results = []

    async def async_update_service_call_result(self, result):
        self.results.append(result)


class ToolLabelLimiterTests(TestCase):
    def test_invalid_control_long_and_surrogate_names(self):
        limiter = ToolLabelLimiter()
        self.assertEqual("__invalid__", limiter.normalize(""))
        self.assertEqual("__invalid__", limiter.normalize("a\x00b"))
        self.assertEqual("__invalid__", limiter.normalize("x" * 257))
        self.assertEqual("__invalid__", limiter.normalize("\ud800"))
        self.assertEqual("日" * 85, limiter.normalize("日" * 85))  # 255 bytes
        self.assertEqual("__invalid__", limiter.normalize("日" * 86))  # 258 bytes

    def test_escapes_aggregate_label_names(self):
        limiter = ToolLabelLimiter()
        self.assertEqual("\\__invalid__", limiter.normalize("__invalid__"))
        self.assertEqual("\\__overflow__", limiter.normalize("__overflow__"))
        self.assertEqual("\\\\__invalid__", limiter.normalize("\\__invalid__"))
        self.assertEqual("lookup", limiter.normalize("lookup"))

    def test_bounds_distinct_labels(self):
        limiter = ToolLabelLimiter(max_distinct=2)
        self.assertEqual("a", limiter.normalize("a"))
        self.assertEqual("b", limiter.normalize("b"))
        self.assertEqual("a", limiter.normalize("a"))
        self.assertEqual("c", limiter.normalize("c"))
        self.assertEqual(2, limiter.count())
        self.assertEqual("b", limiter.normalize("b"))
        self.assertEqual(2, limiter.count())

    def test_expired_labels_leave_the_lru(self):
        now = [0.0]
        limiter = ToolLabelLimiter(
            max_distinct=2, ttl_seconds=5.0, clock=lambda: now[0],
        )
        self.assertEqual("a", limiter.normalize("a"))
        self.assertEqual("b", limiter.normalize("b"))
        now[0] = 4.0
        self.assertEqual("a", limiter.normalize("a"))
        now[0] = 6.0
        self.assertEqual(1, limiter.count())
        self.assertEqual("b", limiter.normalize("b"))
        self.assertEqual(2, limiter.count())

    def test_zero_capacity_still_uses_overflow(self):
        limiter = ToolLabelLimiter(max_distinct=0)
        self.assertEqual("__overflow__", limiter.normalize("lookup"))

    def test_ret_code_and_timeout_helpers(self):
        self.assertEqual(0, ret_code_for_status(RetStatus.RetSuccess, 503))
        self.assertEqual(503, ret_code_for_status(RetStatus.RetFail, 503))
        self.assertEqual(404, ret_code_for_status(RetStatus.RetFail, 404))
        self.assertEqual(-1, ret_code_for_status(RetStatus.RetFail, 200))
        self.assertEqual(-1, ret_code_for_status(RetStatus.RetTimeout, 0))
        self.assertTrue(is_timeout_error(TimeoutError()))
        self.assertTrue(is_timeout_error(httpx.TimeoutException("slow")))
        self.assertTrue(is_timeout_error(ExceptionGroup("g", [TimeoutError()])))
        wrapped = RuntimeError("wrapped")
        wrapped.__cause__ = httpx.TimeoutException("slow")
        self.assertTrue(is_timeout_error(wrapped))
        self.assertFalse(is_timeout_error(RuntimeError("no")))
        self.assertTrue(PolarisA2AAgent._is_retryable(httpx.TimeoutException("slow")))
        self.assertEqual(
            RetStatus.RetTimeout,
            classify_a2a_call(A2ACallObservation(), httpx.TimeoutException("slow")),
        )

    def test_v2_support_guard_uses_the_core_contract(self):
        metrics, pull_labels, push_labels = require_v2_monitoring_support()
        self.assertIn("upstream_rq_total", metrics)
        self.assertIn("metric_name", pull_labels)
        self.assertNotIn("metric_name", push_labels)
        self.assertNotIn("callee_instance_type", push_labels)

    def test_v2_support_guard_reports_missing_core_fields(self):
        with patch(
            "polaris_ai.monitoring.inspect.signature",
            return_value=SimpleNamespace(parameters={}),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "PrometheusConfig fields.*ServiceCallResult fields",
            ):
                require_v2_monitoring_support()


class CloseReporterSignatureTests(TestCase):
    def test_close_shapes_use_a_compatible_call_convention(self):
        class PositionalOrKeyword:
            def __init__(self):
                self.timeout = None

            def close(self, timeout=1.0):
                self.timeout = timeout
                return True

        class KeywordOnly:
            def __init__(self):
                self.timeout = None

            def close(self, *, timeout=1.0):
                self.timeout = timeout
                return True

        class Kwargs:
            def __init__(self):
                self.kwargs = {}

            def close(self, **kwargs):
                self.kwargs = kwargs
                return True

        class PositionalOnly:
            def __init__(self):
                self.timeout = None

            def close(self, timeout, /):
                self.timeout = timeout
                return True

        class NoArgs:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True
                return True

        positional_or_keyword = PositionalOrKeyword()
        keyword_only = KeywordOnly()
        kwargs = Kwargs()
        positional_only = PositionalOnly()
        no_args = NoArgs()
        for reporter in (
            positional_or_keyword, keyword_only, kwargs, positional_only, no_args,
        ):
            self.assertTrue(close_reporter_sync(reporter, 2.5))
        self.assertEqual(2.5, positional_or_keyword.timeout)
        self.assertEqual(2.5, keyword_only.timeout)
        self.assertEqual({"timeout": 2.5}, kwargs.kwargs)
        self.assertEqual(2.5, positional_only.timeout)
        self.assertTrue(no_args.closed)


class MCPTransportTests(IsolatedAsyncioTestCase):
    async def test_records_only_tools_call_status_and_zero_on_error(self):
        calls = []

        def handler(request):
            calls.append(request.content)
            return httpx2.Response(503)

        transport = ToolCallObservingTransport(httpx2.MockTransport(handler))
        observation = MCPCallObservation("lookup")
        token = bind_mcp_observation(observation)
        try:
            async with httpx2.AsyncClient(transport=transport) as client:
                await client.post("http://upstream/mcp", json={
                    "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {},
                })
                self.assertEqual(0, observation.http_status)
                await client.post("http://upstream/mcp", json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "lookup"},
                })
                self.assertEqual(503, observation.http_status)
                await client.post("http://upstream/mcp", json={
                    "jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {},
                })
                self.assertEqual(503, observation.http_status)
        finally:
            reset_mcp_observation(token)
        self.assertEqual(3, len(calls))

    async def test_transport_error_records_zero(self):
        def handler(request):
            raise httpx2.ConnectError("offline", request=request)

        transport = ToolCallObservingTransport(httpx2.MockTransport(handler))
        observation = MCPCallObservation("lookup")
        observation.http_status = 200
        token = bind_mcp_observation(observation)
        try:
            async with httpx2.AsyncClient(transport=transport) as client:
                with self.assertRaises(httpx2.ConnectError):
                    await client.post("http://upstream/mcp", json={
                        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "lookup"},
                    })
            self.assertEqual(0, observation.http_status)
        finally:
            reset_mcp_observation(token)


class MCPObservationEndToEndTests(IsolatedAsyncioTestCase):
    async def test_streamable_http_tool_call_reports_status_and_tool_name(self):
        server = MCPServer("obs-mcp")

        @server.tool()
        async def lookup(text: str) -> str:
            return text

        app = server.streamable_http_app(
            streamable_http_path="/mcp", stateless_http=True, host="127.0.0.1",
        )
        transport = httpx2.ASGITransport(app=app)
        methods = []

        async def serve(request):
            if request.method == "POST":
                body = json.loads(request.content)
                methods.append(body.get("method"))
            return await transport.handle_async_request(request)

        def create_http_client(*, headers=None, timeout=None, auth=None):
            return httpx2.AsyncClient(
                headers=headers, timeout=timeout,
                transport=httpx2.MockTransport(serve),
            )

        consumer = SyncConsumer()
        reporter = PolarisCallReporter(consumer, "ns")
        client = PolarisMCPClient(
            name="obs_mcp",
            is_stateful=False,
            mcp_config=HttpMCPConfig(url="http://127.0.0.1:8080/mcp"),
            reporter=reporter,
            service="obs-mcp",
            host="127.0.0.1",
            port=8080,
        )
        with patch("agentscope.mcp._mcp_client.create_mcp_http_client", create_http_client):
            async with server.session_manager.run():
                tool = await client.get_tool("lookup")
                result = await tool.call(text="hello")
        reporter.close()
        self.assertNotEqual(ToolResultState.ERROR, result.state)
        self.assertIn("tools/list", methods)
        self.assertIn("tools/call", methods)
        self.assertEqual(1, len(consumer.results))
        reported = consumer.results[0]
        self.assertEqual("tools/call", reported.get_method())
        self.assertEqual("lookup", reported.get_tool_name())
        self.assertEqual("mcp", reported.instance_type)
        self.assertEqual(200, reported.get_http_status())
        self.assertEqual(0, reported.get_ret_code())
        self.assertEqual(RetStatus.RetSuccess, reported.get_ret_status())
        self.assertGreater(reported.get_completed_at(), 0)
        self.assertGreaterEqual(reported.get_delay_ns(), 0)

    async def test_stream_progress_tool_call_observes_status(self):
        server = MCPServer("obs-stream-mcp")

        @server.tool()
        async def lookup(text: str) -> str:
            return text

        app = server.streamable_http_app(
            streamable_http_path="/mcp", stateless_http=True, host="127.0.0.1",
        )
        transport = httpx2.ASGITransport(app=app)

        async def serve(request):
            return await transport.handle_async_request(request)

        def create_http_client(*, headers=None, timeout=None, auth=None):
            return httpx2.AsyncClient(
                headers=headers, timeout=timeout,
                transport=httpx2.MockTransport(serve),
            )

        consumer = SyncConsumer()
        reporter = PolarisCallReporter(consumer, "ns")
        client = PolarisMCPClient(
            name="obs_mcp",
            is_stateful=False,
            mcp_config=HttpMCPConfig(url="http://127.0.0.1:8080/mcp"),
            reporter=reporter,
            service="obs-mcp",
            host="127.0.0.1",
            port=8080,
            stream_progress=True,
        )
        with patch("agentscope.mcp._mcp_client.create_mcp_http_client", create_http_client):
            async with server.session_manager.run():
                tool = await client.get_tool("lookup")
                chunks = [chunk async for chunk in await tool.call(text="hello")]
        reporter.close()
        self.assertTrue(chunks[-1].is_last)
        self.assertEqual(1, len(consumer.results))
        reported = consumer.results[0]
        self.assertEqual("tools/call", reported.get_method())
        self.assertEqual("lookup", reported.get_tool_name())
        self.assertEqual(200, reported.get_http_status())
        self.assertEqual(RetStatus.RetSuccess, reported.get_ret_status())

    async def test_tool_error_uses_failure_status_without_http_error(self):
        consumer = SyncConsumer()
        reporter = PolarisCallReporter(consumer, "ns")
        client = PolarisMCPClient(
            name="obs_mcp",
            is_stateful=False,
            mcp_config=HttpMCPConfig(url="http://127.0.0.1:8080/mcp"),
            reporter=reporter,
            service="obs-mcp",
            host="127.0.0.1",
            port=8080,
        )
        class Result:
            state = ToolResultState.ERROR

        async def get_tool(_self, name):
            async def call(**_kwargs):
                return Result()

            return SimpleNamespace(call=call)

        with patch("agentscope.mcp._mcp_client.MCPClient.get_tool", get_tool):
            wrapped = await client.get_tool("lookup")
            await wrapped.call()
        reporter.close()
        reported = consumer.results[0]
        self.assertEqual(RetStatus.RetFail, reported.get_ret_status())
        self.assertEqual(-1, reported.get_ret_code())
        self.assertEqual(0, reported.get_http_status())


class A2AObservationUnitTests(IsolatedAsyncioTestCase):
    def test_normalize_task_state(self):
        self.assertEqual("completed", normalize_task_state(TaskState.TASK_STATE_COMPLETED))
        self.assertEqual("input-required",
                         normalize_task_state(TaskState.TASK_STATE_INPUT_REQUIRED))
        self.assertEqual("", normalize_task_state(TaskState.TASK_STATE_UNSPECIFIED))
        self.assertEqual("completed", normalize_task_state("TASK_STATE_COMPLETED"))
        self.assertEqual("working", normalize_task_state("working"))
        self.assertEqual("canceled", normalize_task_state("cancelled"))
        self.assertEqual("unknown", normalize_task_state(object()))

    def test_observation_frames_and_conflicts(self):
        observation = A2ACallObservation()
        message = StreamResponse()
        message.message.message_id = "m1"
        observation.observe_result(message)
        self.assertEqual("message", observation.result_kind)
        self.assertEqual(RetStatus.RetSuccess, classify_a2a_call(observation))

        observation.observe_result(message)
        self.assertTrue(observation.conflict)
        self.assertEqual(RetStatus.RetFail, classify_a2a_call(observation))

        task = A2ACallObservation()
        frame = StreamResponse()
        frame.task.id = "t1"
        frame.task.status.state = TaskState.TASK_STATE_COMPLETED
        task.observe_result(frame)
        self.assertEqual("task", task.result_kind)
        self.assertEqual("completed", task.task_state)
        self.assertEqual(RetStatus.RetSuccess, classify_a2a_call(task))

        failed = A2ACallObservation()
        update = StreamResponse()
        update.status_update.task_id = "t1"
        update.status_update.status.state = TaskState.TASK_STATE_WORKING
        failed.observe_result(update)
        self.assertEqual(RetStatus.RetUnknown, classify_a2a_call(failed))
        update2 = StreamResponse()
        update2.status_update.task_id = "t1"
        update2.status_update.status.state = TaskState.TASK_STATE_FAILED
        failed.observe_result(update2)
        self.assertEqual(RetStatus.RetFail, classify_a2a_call(failed))

        response = SendMessageResponse()
        response.message.message_id = "m1"
        direct = A2ACallObservation()
        direct.observe_result(response)
        self.assertEqual(RetStatus.RetSuccess, classify_a2a_call(direct))

        self.assertEqual(RetStatus.RetFail, classify_a2a_call(A2ACallObservation()))
        self.assertEqual(RetStatus.RetTimeout,
                         classify_a2a_call(A2ACallObservation(), TimeoutError()))
        self.assertEqual(RetStatus.RetUnknown,
                         classify_a2a_call(A2ACallObservation(), asyncio.CancelledError()))
        self.assertEqual(RetStatus.RetUnknown,
                         classify_a2a_call(A2ACallObservation(), GeneratorExit()))
        self.assertEqual(RetStatus.RetFail,
                         classify_a2a_call(A2ACallObservation(), RuntimeError("x")))

    def test_classify_a2a_request(self):
        def post_jsonrpc(method):
            return httpx.Request("POST", "http://agent/", json={
                "jsonrpc": "2.0", "id": 1, "method": method, "params": {},
            })

        self.assertEqual("SendMessage", classify_a2a_request(post_jsonrpc("SendMessage")))
        self.assertEqual("SendStreamingMessage",
                         classify_a2a_request(post_jsonrpc("SendStreamingMessage")))
        self.assertEqual("SendMessage", classify_a2a_request(post_jsonrpc("message/send")))
        self.assertEqual("SendStreamingMessage",
                         classify_a2a_request(post_jsonrpc("message/stream")))
        self.assertIsNone(classify_a2a_request(post_jsonrpc("GetTask")))
        self.assertEqual("SendMessage", classify_a2a_request(
            httpx.Request("POST", "http://agent/v1/message:send", json={})))
        self.assertEqual("SendStreamingMessage", classify_a2a_request(
            httpx.Request("POST", "http://agent/message:stream", json={})))
        self.assertIsNone(classify_a2a_request(
            httpx.Request("GET", "http://agent/message:send")))

    async def test_interceptor_records_operation_and_stream_state(self):
        observation = A2ACallObservation()
        token = bind_a2a_observation(observation)
        try:
            interceptor = A2ACompletionInterceptor()
            await interceptor.before(SimpleNamespace(method="send_message_streaming"))
            self.assertEqual("SendStreamingMessage", observation.operation)
            frame = StreamResponse()
            frame.task.id = "task-1"
            frame.task.status.state = TaskState.TASK_STATE_WORKING
            await interceptor.after(SimpleNamespace(
                method="send_message_streaming", result=frame))
            self.assertEqual("working", observation.task_state)
            self.assertEqual(RetStatus.RetUnknown, classify_a2a_call(observation))
            done = StreamResponse()
            done.status_update.task_id = "task-1"
            done.status_update.status.state = TaskState.TASK_STATE_COMPLETED
            await interceptor.after(SimpleNamespace(
                method="send_message_streaming", result=done))
            self.assertEqual(RetStatus.RetSuccess, classify_a2a_call(observation))
            await interceptor.after(SimpleNamespace(method="get_task", result=done))
            self.assertEqual(RetStatus.RetSuccess, classify_a2a_call(observation))
        finally:
            reset_a2a_observation(token)

    async def test_transport_records_send_status_and_ignores_other_requests(self):
        statuses = []

        async def handler(request):
            statuses.append(str(request.url))
            return httpx.Response(503)

        transport = A2AObservingTransport(httpx.MockTransport(handler))
        observation = A2ACallObservation()
        token = bind_a2a_observation(observation)
        try:
            async with httpx.AsyncClient(transport=transport) as client:
                await client.post("http://agent/", json={
                    "jsonrpc": "2.0", "id": 1, "method": "GetTask", "params": {},
                })
                self.assertEqual(0, observation.http_status)
                self.assertEqual("", observation.operation)
                await client.post("http://agent/", json={
                    "jsonrpc": "2.0", "id": 2, "method": "SendStreamingMessage",
                    "params": {},
                })
                self.assertEqual(503, observation.http_status)
                self.assertEqual("SendStreamingMessage", observation.operation)
        finally:
            reset_a2a_observation(token)
        self.assertEqual(2, len(statuses))

    async def test_transport_error_records_zero_status(self):
        def handler(request):
            raise httpx.ConnectError("offline", request=request)

        transport = A2AObservingTransport(httpx.MockTransport(handler))
        observation = A2ACallObservation()
        observation.http_status = 200
        token = bind_a2a_observation(observation)
        try:
            async with httpx.AsyncClient(transport=transport) as client:
                with self.assertRaises(httpx.ConnectError):
                    await client.post("http://agent/", json={
                        "jsonrpc": "2.0", "id": 1, "method": "SendMessage",
                        "params": {},
                    })
            self.assertEqual(0, observation.http_status)
        finally:
            reset_a2a_observation(token)


class A2AObservationEndToEndTests(IsolatedAsyncioTestCase):
    async def test_default_factory_reports_jsonrpc_send_message_status(self):
        reporter = CollectingReporter()
        calls = reporter.calls

        sent = []

        async def serve(request):
            data = json.loads(request.content)
            sent.append(data.get("method"))
            return httpx.Response(200, json={
                "jsonrpc": "2.0",
                "id": data["id"],
                "result": {"message": {
                    "messageId": "reply", "contextId": "ctx",
                    "role": "ROLE_AGENT", "parts": [{"text": "ok"}],
                }},
            })

        card = native_card()
        resolver = FakeResolver([resolved(card)])
        mock = httpx.MockTransport(serve)
        with patch("polaris_ai.a2a.observation.httpx.AsyncHTTPTransport",
                   lambda *args, **kwargs: mock):
            async with PolarisA2AAgent(
                resolver, "weather-agent", reporter=reporter,
            ) as agent:
                reply = await agent.reply(UserMsg(name="user", content="hello"))
            self.assertIsNone(agent._observed_httpx_client)
        self.assertEqual("ok", reply.get_text_content())
        self.assertEqual(["SendMessage"], sent)
        self.assertEqual(1, len(calls))
        reported = calls[0]
        self.assertEqual("SendMessage", reported["method"])
        self.assertEqual("a2a", reported["instance_type"])
        self.assertEqual(200, reported["http_status"])
        self.assertEqual(0, reported["ret_code"])
        self.assertEqual(RetStatus.RetSuccess, reported["ret_status"])
        self.assertEqual("", reported["tool_name"])
        self.assertEqual("10.0.0.1", reported["host"])
        self.assertEqual(1, reported["port"])

    async def test_default_factory_reports_streaming_operation(self):
        reporter = CollectingReporter()
        calls = reporter.calls

        sent = []

        async def serve(request):
            data = json.loads(request.content)
            sent.append(data.get("method"))
            frame = {"jsonrpc": "2.0", "id": data["id"], "result": {"message": {
                "messageId": "reply", "contextId": "ctx",
                "role": "ROLE_AGENT", "parts": [{"text": "streamed"}],
            }}}
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"},
                content=f"data: {json.dumps(frame)}\n\n".encode(),
            )

        card = native_card()
        card.capabilities.streaming = True
        resolver = FakeResolver([resolved(card)])
        mock = httpx.MockTransport(serve)
        with patch("polaris_ai.a2a.observation.httpx.AsyncHTTPTransport",
                   lambda *args, **kwargs: mock):
            async with PolarisA2AAgent(
                resolver, "weather-agent", reporter=reporter,
            ) as agent:
                reply = await agent.reply(UserMsg(name="user", content="hello"))
        self.assertEqual("streamed", reply.get_text_content())
        self.assertEqual(["SendStreamingMessage"], sent)
        self.assertEqual("SendStreamingMessage", calls[0]["method"])
        self.assertEqual(200, calls[0]["http_status"])
        self.assertEqual(RetStatus.RetSuccess, calls[0]["ret_status"])

    async def test_http_error_status_is_reported(self):
        reporter = CollectingReporter()
        calls = reporter.calls

        async def serve(request):
            request.read()
            return httpx.Response(403, json={"error": "forbidden"})

        card = native_card()
        resolver = FakeResolver([resolved(card)])
        mock = httpx.MockTransport(serve)
        with patch("polaris_ai.a2a.observation.httpx.AsyncHTTPTransport",
                   lambda *args, **kwargs: mock):
            async with PolarisA2AAgent(
                resolver, "weather-agent", reporter=reporter,
            ) as agent:
                with self.assertRaises(Exception):
                    await agent.reply(UserMsg(name="user", content="hello"))
        self.assertEqual(1, len(calls))
        self.assertEqual(403, calls[0]["http_status"])
        self.assertEqual(403, calls[0]["ret_code"])
        self.assertEqual(RetStatus.RetFail, calls[0]["ret_status"])
        self.assertEqual("SendMessage", calls[0]["method"])


class CallReporterQueueTests(IsolatedAsyncioTestCase):
    async def test_bounded_queue_drops_and_close_drains(self):
        consumer = BlockingConsumer()
        reporter = PolarisCallReporter(consumer, "ns", queue_capacity=1)
        self.assertTrue(reporter.submit("a"))
        self.assertTrue(consumer.started.wait(2))
        self.assertTrue(reporter.submit("b"))
        self.assertFalse(reporter.submit("c"))
        self.assertEqual(1, reporter.dropped)
        consumer.release.set()
        reporter.close()
        self.assertEqual(["a", "b"], consumer.results)
        self.assertEqual(2, reporter.delivered)

    async def test_update_failure_is_classified(self):
        reporter = PolarisCallReporter(FailingConsumer(), "ns")
        reporter.submit("x")
        reporter.close()
        self.assertEqual({"RuntimeError": 1}, reporter.update_failures)
        self.assertEqual(0, reporter.dropped)

    async def test_async_only_consumer_fallback(self):
        consumer = AsyncOnlyConsumer()
        reporter = PolarisCallReporter(consumer, "ns")
        reporter.submit("x")
        reporter.close()
        self.assertEqual(["x"], consumer.results)
        self.assertEqual(1, reporter.delivered)

    async def test_close_reentry_finishes_a_blocked_worker(self):
        consumer = BlockingConsumer()
        reporter = PolarisCallReporter(consumer, "ns", queue_capacity=1)
        self.assertTrue(reporter.submit("a"))
        self.assertTrue(consumer.started.wait(2))
        self.assertTrue(reporter.submit("b"))
        self.assertFalse(reporter.close(timeout=0.05))
        consumer.release.set()
        self.assertTrue(reporter.close(timeout=2))
        self.assertEqual(["a", "b"], consumer.results)
        self.assertFalse(reporter.stats()["worker_alive"])
        self.assertEqual(0, reporter.stats()["queue_size"])

    async def test_submit_after_close_is_counted_without_starting_a_worker(self):
        reporter = PolarisCallReporter(SyncConsumer(), "ns")
        self.assertTrue(reporter.close())
        self.assertFalse(reporter.submit("x"))
        self.assertEqual(1, reporter.dropped)
        self.assertFalse(reporter.stats()["worker_alive"])

    async def test_async_only_consumer_reuses_one_worker_loop(self):
        class LoopConsumer:
            def __init__(self):
                self.loops = []

            async def async_update_service_call_result(self, result):
                self.loops.append(id(asyncio.get_running_loop()))

        consumer = LoopConsumer()
        reporter = PolarisCallReporter(consumer, "ns")
        reporter.submit("x")
        reporter.submit("y")
        self.assertTrue(reporter.close())
        self.assertEqual(2, len(consumer.loops))
        self.assertEqual(1, len(set(consumer.loops)))

    async def test_worker_close_cancels_pending_loop_tasks(self):
        class BackgroundConsumer:
            def __init__(self):
                self.task = None

            async def async_update_service_call_result(self, result):
                async def background():
                    await asyncio.sleep(30)

                self.task = asyncio.create_task(background())
                await asyncio.sleep(0)

        consumer = BackgroundConsumer()
        reporter = PolarisCallReporter(consumer, "ns")
        reporter.submit("x")
        self.assertTrue(reporter.close())
        self.assertIsNotNone(consumer.task)
        self.assertTrue(consumer.task.done())
        self.assertTrue(consumer.task.cancelled())

    async def test_concurrent_submit_keeps_delivery_and_drop_counts_consistent(self):
        consumer = SyncConsumer()
        reporter = PolarisCallReporter(consumer, "ns", queue_capacity=512)

        def submit_many():
            for index in range(50):
                reporter.submit(index)

        threads = [threading.Thread(target=submit_many) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertTrue(reporter.close(timeout=5))
        self.assertEqual(200, reporter.delivered + reporter.dropped)
        self.assertEqual(200, reporter.delivered)
