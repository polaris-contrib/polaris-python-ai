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
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.client.errors import A2AClientError, A2AClientTimeoutError
from a2a.types import AgentCapabilities, AgentCard, AgentInterface
from agentscope.agent import A2AAgent
from agentscope.event import ReplyStartEvent
from agentscope.message import Msg, TextBlock, UserMsg
from polaris.pkg.model.service import RetStatus

from polaris_ai.a2a.resolver import ResolvedAgentCard
from polaris_ai.agentscope import PolarisA2AAgent


def resolved(card, *, instance_id="i-1", host="10.0.0.1", port=1, card_json=None):
    interface = (
        card.supported_interfaces[0]
        if card.supported_interfaces
        else AgentInterface(
            url="http://10.0.0.1:8080/",
            protocol_binding="JSONRPC",
            protocol_version="1.0",
        )
    )
    return ResolvedAgentCard(
        instance_id=instance_id,
        host=host,
        port=port,
        version=card.version,
        card=card,
        card_json=card_json or f"card-{instance_id}",
        a2a_version="1.0",
        interface=interface,
    )


def native_card(name="weather-agent", version="1.0", description=""):
    return AgentCard(
        name=name,
        version=version,
        description=description,
        supported_interfaces=[AgentInterface(
            url="http://10.0.0.1:8080/",
            protocol_binding="JSONRPC",
            protocol_version="1.0",
        )],
    )


def http_agent_factory(http_client):
    def create(card):
        client = ClientFactory(ClientConfig(
            streaming=True,
            httpx_client=http_client,
            supported_protocol_bindings=[card.supported_interfaces[0].protocol_binding],
        )).create(card)
        return A2AAgent(card, client=client)

    return create


async def send_reply(agent, text, streaming):
    inputs = UserMsg(name="user", content=text)
    if not streaming:
        return await agent.reply(inputs)
    events = [event async for event in agent.reply_stream(inputs, yield_final_msg=True)]
    return events[-1]


def message_result(text, context_id):
    return {"message": {
        "messageId": "reply", "contextId": context_id, "role": "ROLE_AGENT",
        "parts": [{"text": text}],
    }}


class FakeResolver:
    def __init__(self, cards):
        self.cards = list(cards)
        self.resolve_calls = 0
        self.invalidated = []
        self.closed = False
        self.consumer = None
        self.exclude_calls = []

    async def async_resolve_card(self, agent_name, **kwargs):
        self.resolve_calls += 1
        self.exclude_calls.append(kwargs.get("exclude"))
        item = self.cards.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def invalidate(self, agent_name, **kwargs):
        self.invalidated.append((agent_name, kwargs))

    async def async_close(self):
        self.closed = True


class FakeAgent:
    def __init__(self, card, *, error=None, error_after_event=False,
                 local_start_event=False):
        self.card = card
        self.error = error
        self.error_after_event = error_after_event
        self.local_start_event = local_start_event
        self.closed = False
        self.state = SimpleNamespace(context_id=None, observed_context=[])

    async def __aenter__(self):
        return self

    async def aclose(self):
        self.closed = True

    async def reply_stream(self, inputs, *, yield_final_msg=False):
        if self.local_start_event:
            yield ReplyStartEvent(session_id="session", reply_id="reply", name="remote")
        if self.error_after_event:
            yield "event"
        if self.error is not None:
            raise self.error
        yield "event"
        yield Msg(name="assistant", role="assistant", content=[TextBlock(text="ok")])

    async def reply(self, inputs):
        return Msg(name="assistant", role="assistant", content=[TextBlock(text="replaced")])

    async def observe(self, msgs):
        self.state.observed_context.extend(msgs if isinstance(msgs, list) else [msgs])


class BlockingAgent:
    def __init__(self):
        self.started = asyncio.Event()
        self.closed = False

    async def __aenter__(self):
        return self

    async def aclose(self):
        self.closed = True

    async def reply_stream(self, inputs, *, yield_final_msg=False):
        self.started.set()
        await asyncio.sleep(30)
        yield Msg(name="assistant", role="assistant", content=[TextBlock(text="late")])


class BlockingCloseAgent(FakeAgent):
    def __init__(self):
        super().__init__("card-1")
        self.close_started = asyncio.Event()
        self.release_close = asyncio.Event()

    async def aclose(self):
        self.close_started.set()
        await self.release_close.wait()
        self.closed = True


class FakeReporter:
    def __init__(self):
        self.calls = []

    async def report(self, **kwargs):
        self.calls.append(kwargs)


class PolarisA2AAgentTests(IsolatedAsyncioTestCase):
    async def test_protocol_working_task_prevents_retry_without_content_events(self):
        class WorkingThenDisconnect(httpx.AsyncByteStream):
            def __init__(self, request_id):
                self.request_id = request_id

            async def __aiter__(self):
                frame = json.dumps({
                    "jsonrpc": "2.0",
                    "id": self.request_id,
                    "result": {"task": {
                        "id": "task-one",
                        "contextId": "context-one",
                        "status": {"state": "TASK_STATE_WORKING"},
                    }},
                })
                yield f"data: {frame}\n\n".encode()
                raise httpx.ReadError("disconnected after accepting the task")

        async def serve(request):
            data = json.loads(request.content)
            requests.append(data)
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"},
                stream=WorkingThenDisconnect(data["id"]),
            )

        card = native_card()
        card.capabilities.CopyFrom(AgentCapabilities(streaming=True))
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                requests = []
                resolver = FakeResolver([resolved(card), resolved(card, instance_id="i-2")])
                async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as http:
                    async with PolarisA2AAgent(
                        resolver, "weather-agent", agent_factory=http_agent_factory(http),
                    ) as agent:
                        with self.assertRaisesRegex(A2AClientError, "after accepting"):
                            await send_reply(agent, "one operation", streaming)
                        self.assertEqual("context-one", agent.agent.state.context_id)
                self.assertEqual(1, len(requests))
                self.assertEqual(1, resolver.resolve_calls)

    async def test_tenant_change_does_not_migrate_remote_session(self):
        def tenant_card(tenant):
            card = native_card()
            card.supported_interfaces[0].protocol_binding = "HTTP+JSON"
            card.supported_interfaces[0].tenant = tenant
            return resolved(card)

        sent = []

        async def serve(request):
            sent.append((request.url.path, json.loads(request.content)["message"]))
            tenant = "a" if len(sent) == 1 else "b"
            return httpx.Response(200, json=message_result("ok", f"context-{tenant}"))

        resolver = FakeResolver([tenant_card("tenant-a"), tenant_card("tenant-b")])
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as http:
            async with PolarisA2AAgent(
                resolver, "weather-agent", agent_factory=http_agent_factory(http),
            ) as agent:
                await send_reply(agent, "first", False)
                self.assertEqual("context-a", agent.agent.state.context_id)
                await send_reply(agent, "second", False)
        self.assertEqual(
            ["/tenant-a/message:send", "/tenant-b/message:send"],
            [path for path, _ in sent],
        )
        self.assertNotIn("contextId", sent[1][1])

    async def test_retry_reuses_observed_input_but_not_remote_session_ids(self):
        def endpoint_card(host, instance_id, tenant):
            card = native_card()
            interface = card.supported_interfaces[0]
            interface.url = f"http://{host}/"
            interface.protocol_binding = "HTTP+JSON"
            interface.tenant = tenant
            return resolved(card, instance_id=instance_id, host=host)

        first = endpoint_card("10.0.0.1", "i-1", "tenant-a")
        second = endpoint_card("10.0.0.2", "i-2", "tenant-a")
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                sent = []

                async def serve(request):
                    data = json.loads(request.content)["message"]
                    sent.append((request.url.host, data))
                    if len(sent) == 2:
                        raise httpx.ConnectError("unavailable before response")
                    return httpx.Response(200, json=message_result("ok", "remote-context"))

                resolver = FakeResolver([first, first, first, second])
                async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as http:
                    async with PolarisA2AAgent(
                        resolver, "weather-agent", agent_factory=http_agent_factory(http),
                    ) as agent:
                        await send_reply(agent, "establish session", False)
                        await agent.observe(UserMsg(name="user", content="observed"))
                        reply = await send_reply(agent, "current", streaming)
                        self.assertEqual("ok", reply.get_text_content())

                self.assertEqual(["10.0.0.1", "10.0.0.1", "10.0.0.2"], [host for host, _ in sent])
                original, retry = sent[1][1], sent[2][1]
                self.assertEqual([{"text": "observed"}, {"text": "current"}], retry["parts"])
                self.assertEqual(original["parts"], retry["parts"])
                self.assertEqual("remote-context", original["contextId"])
                self.assertNotIn("contextId", retry)
                self.assertNotIn("taskId", retry)

    async def test_first_call_resolves_once_and_network_error_rebuilds_client(self):
        first = FakeAgent("card-1", error=OSError("connection reset"))
        second = FakeAgent("card-2")
        agents = [first, second]
        resolver = FakeResolver([
            resolved(native_card()), resolved(native_card(), instance_id="i-2"),
        ])
        async with PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=lambda card: agents.pop(0),
        ) as agent:
            reply = await agent.reply("hello")
            self.assertEqual("replaced", reply.get_text_content())
            self.assertEqual(2, resolver.resolve_calls)
            self.assertTrue(first.closed)
            self.assertFalse(second.closed)
        self.assertTrue(second.closed)
        self.assertTrue(resolver.closed)

    async def test_local_reply_start_event_does_not_block_network_retry(self):
        first = FakeAgent(
            "card-1",
            error=OSError("connection reset"),
            local_start_event=True,
        )
        second = FakeAgent("card-2")
        agents = [first, second]
        resolver = FakeResolver([
            resolved(native_card()), resolved(native_card(), instance_id="i-2"),
        ])
        async with PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=lambda card: agents.pop(0),
        ) as agent:
            reply = await agent.reply("hello")
        self.assertEqual("replaced", reply.get_text_content())
        self.assertEqual(2, resolver.resolve_calls)
        self.assertTrue(first.closed)
        self.assertTrue(second.closed)

    async def test_business_error_does_not_switch_instance(self):
        first = FakeAgent("card-1", error=RuntimeError("business failure"))
        resolver = FakeResolver([resolved(native_card())])
        agent = PolarisA2AAgent(resolver, "weather-agent", agent_factory=lambda card: first)
        with self.assertRaisesRegex(RuntimeError, "business failure"):
            await agent.reply("hello")
        self.assertEqual(1, resolver.resolve_calls)
        self.assertFalse(first.closed)
        await agent.aclose()

    async def test_stream_does_not_retry_after_delivering_an_event(self):
        first = FakeAgent("card-1", error=OSError("connection reset"), error_after_event=True)
        resolver = FakeResolver([resolved(native_card())])
        agent = PolarisA2AAgent(resolver, "weather-agent", agent_factory=lambda card: first)
        events = []
        with self.assertRaises(OSError):
            async for event in agent.reply_stream("hello"):
                events.append(event)
        self.assertEqual(["event"], events)
        self.assertEqual(1, resolver.resolve_calls)
        await agent.aclose()

    async def test_explicit_invalidation_forces_next_call_to_resolve(self):
        first = FakeAgent("card-1")
        second = FakeAgent("card-2")
        agents = [first, second]
        resolver = FakeResolver([
            resolved(native_card()), resolved(native_card(), instance_id="i-2"),
        ])
        agent = PolarisA2AAgent(resolver, "weather-agent", agent_factory=lambda card: agents.pop(0))
        await agent.reply("hello")
        await agent.invalidate()
        self.assertTrue(first.closed)
        self.assertEqual("weather-agent", resolver.invalidated[0][0])
        await agent.reply("hello")
        self.assertEqual(2, resolver.resolve_calls)
        await agent.aclose()

    async def test_cancellation_closes_current_client_and_resolver(self):
        first = BlockingAgent()
        resolver = FakeResolver([resolved(native_card())])
        async with PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=lambda card: first,
        ) as agent:
            task = asyncio.create_task(agent.reply("hello"))
            self.assertTrue(await asyncio.wait_for(first.started.wait(), 2))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(first.closed)
        self.assertTrue(resolver.closed)

    async def test_successful_reply_reports_a2a_method_and_endpoint(self):
        resolver = FakeResolver([resolved(native_card())])
        reporter = FakeReporter()
        agent = PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=lambda card: FakeAgent(card),
            reporter=reporter,
        )
        await agent.reply("hello")
        await agent.aclose()
        self.assertEqual(1, len(reporter.calls))
        self.assertEqual("SendMessage", reporter.calls[0]["method"])
        self.assertEqual("a2a", reporter.calls[0]["instance_type"])
        self.assertEqual("10.0.0.1", reporter.calls[0]["host"])
        self.assertEqual(1, reporter.calls[0]["port"])
        self.assertTrue(reporter.calls[0]["success"])

    async def test_kwargs_factory_that_ignores_client_reports_success(self):
        resolver = FakeResolver([resolved(native_card())])
        reporter = FakeReporter()

        def factory(card, **_kwargs):
            return FakeAgent(card)

        agent = PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=factory,
            reporter=reporter,
        )
        await agent.reply("hello")
        await agent.aclose()

        self.assertEqual(1, len(reporter.calls))
        self.assertTrue(reporter.calls[0]["success"])
        self.assertEqual(RetStatus.RetSuccess, reporter.calls[0]["ret_status"])

    async def test_owned_reporter_is_closed_with_the_agent(self):
        class Consumer:
            def __init__(self):
                self.results = []

            def sync_update_service_call_result(self, result):
                self.results.append(result)

        resolver = FakeResolver([resolved(native_card())])
        resolver.consumer = Consumer()
        agent = PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=lambda card: FakeAgent(card),
        )
        await agent.reply("hello")
        reporter = agent._reporter
        await agent.aclose()

        self.assertEqual(1, len(resolver.consumer.results))
        self.assertTrue(reporter.stats()["closed"])
        self.assertFalse(reporter.stats()["worker_alive"])

    async def test_borrowed_reporter_is_not_closed_with_the_agent(self):
        class Reporter(FakeReporter):
            def __init__(self):
                super().__init__()
                self.closed = False

            def close(self, timeout=1.0):
                self.closed = True
                return True

        resolver = FakeResolver([resolved(native_card())])
        reporter = Reporter()
        agent = PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=lambda card: FakeAgent(card),
            reporter=reporter,
        )
        await agent.reply("hello")
        await agent.aclose()
        self.assertFalse(reporter.closed)

    async def test_cancelled_aclose_completes_client_and_resolver_cleanup(self):
        first = BlockingCloseAgent()
        resolver = FakeResolver([resolved(native_card())])
        agent = PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=lambda card: first,
        )
        await agent.reply("hello")
        closing = asyncio.create_task(agent.aclose())
        await first.close_started.wait()
        closing.cancel()
        first.release_close.set()
        with self.assertRaises(asyncio.CancelledError):
            await closing

        self.assertTrue(first.closed)
        self.assertTrue(resolver.closed)

    async def test_native_a2a_timeout_is_reported_as_timeout(self):
        timeout = A2AClientTimeoutError("read timeout")
        first = FakeAgent("card-1", error=timeout, local_start_event=True)
        second = FakeAgent("card-2")
        agents = [first, second]
        resolver = FakeResolver([
            resolved(native_card()), resolved(native_card(), instance_id="i-2"),
        ])
        reporter = FakeReporter()
        async with PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=lambda card: agents.pop(0),
            reporter=reporter,
        ) as agent:
            await agent.reply("hello")

        self.assertEqual(2, len(reporter.calls))
        self.assertFalse(reporter.calls[0]["success"])
        self.assertTrue(reporter.calls[0]["timeout"])
        self.assertTrue(reporter.calls[1]["success"])

    async def test_changed_card_on_the_same_instance_switches_client(self):
        first_card = resolved(native_card(), instance_id="i-1")
        changed = resolved(native_card(version="2.0"), instance_id="i-1")
        changed = ResolvedAgentCard(
            instance_id=changed.instance_id,
            host=changed.host,
            port=changed.port,
            version=changed.version,
            card=changed.card,
            card_json="card-v2",
            a2a_version="1.0",
            interface=changed.interface,
        )
        first_agent = FakeAgent("first")
        second_agent = FakeAgent("second")
        agents = [first_agent, second_agent]
        resolver = FakeResolver([first_card, changed])
        agent = PolarisA2AAgent(
            resolver, "weather-agent", agent_factory=lambda card: agents.pop(0),
        )
        await agent.reply("hello")
        await agent.reply("hello")
        self.assertEqual(2, resolver.resolve_calls)
        self.assertTrue(first_agent.closed)
        self.assertFalse(second_agent.closed)
        await agent.aclose()

    async def test_network_failure_excludes_failed_instance_and_uses_replica(self):
        first = FakeAgent("first", error=OSError("connection reset"))
        second = FakeAgent("second")
        agents = [first, second]
        resolver = FakeResolver([
            resolved(native_card(), instance_id="i-1", host="10.0.0.1", port=1),
            resolved(native_card(), instance_id="i-2", host="10.0.0.2", port=2),
        ])
        reporter = FakeReporter()
        async with PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=lambda card: agents.pop(0),
            reporter=reporter,
        ) as agent:
            await agent.reply("hello")
        self.assertEqual(frozenset({"i-1"}), resolver.exclude_calls[1])
        self.assertEqual(("10.0.0.1", 1), (reporter.calls[0]["host"], reporter.calls[0]["port"]))
        self.assertEqual(("10.0.0.2", 2), (reporter.calls[1]["host"], reporter.calls[1]["port"]))

    async def test_recovered_instance_is_reconsidered_on_a_later_call(self):
        first = FakeAgent("first", error=OSError("connection reset"))
        second = FakeAgent("second")
        recovered = FakeAgent("recovered")
        agents = [first, second, recovered]
        resolver = FakeResolver([
            resolved(native_card(), instance_id="i-1", host="10.0.0.1", port=1),
            resolved(native_card(), instance_id="i-2", host="10.0.0.2", port=2),
            resolved(native_card(), instance_id="i-1", host="10.0.0.1", port=1),
        ])
        async with PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=lambda card: agents.pop(0),
        ) as agent:
            await agent.reply("first")
            await agent.reply("second")

        self.assertEqual(
            [frozenset(), frozenset({"i-1"}), frozenset()],
            resolver.exclude_calls,
        )
        self.assertTrue(first.closed)
        self.assertTrue(second.closed)
        self.assertTrue(recovered.closed)

    async def test_refresh_interval_reuses_client_without_discovery(self):
        resolver = FakeResolver([resolved(native_card())])
        agent = PolarisA2AAgent(
            resolver, "weather-agent", agent_factory=lambda card: FakeAgent(card),
            refresh_interval=30,
        )
        await agent.reply("hello")
        await agent.reply("hello")
        self.assertEqual(1, resolver.resolve_calls)
        await agent.aclose()

    async def test_refresh_miss_closes_the_current_client_and_fails_fast(self):
        from polaris_ai.a2a import AgentCardNotFoundError

        first = FakeAgent("first")
        second = FakeAgent("second")
        agents = [first, second]
        resolver = FakeResolver([
            resolved(native_card()),
            AgentCardNotFoundError("no instance"),
            resolved(native_card(), instance_id="i-2"),
        ])
        agent = PolarisA2AAgent(resolver, "weather-agent", agent_factory=lambda card: agents.pop(0))
        await agent.reply("hello")
        self.assertEqual(1, resolver.resolve_calls)
        with self.assertRaises(AgentCardNotFoundError):
            await agent.reply("hello")
        self.assertTrue(first.closed)
        self.assertIsNone(agent.agent)
        self.assertIsNone(agent.resolved)
        self.assertEqual(2, resolver.resolve_calls)

        reply = await agent.reply("hello")
        self.assertEqual("ok", reply.get_text_content())
        self.assertIs(second, agent.agent)
        self.assertEqual(3, resolver.resolve_calls)
        await agent.aclose()

    async def test_card_only_change_keeps_the_remote_session_state(self):
        first = FakeAgent("first")
        second = FakeAgent("second")
        third = FakeAgent("third")
        agents = [first, second, third]
        resolver = FakeResolver([
            resolved(native_card()),
            resolved(native_card()),
            resolved(native_card(description="updated"), card_json="card-v2"),
            resolved(native_card(), instance_id="i-2"),
        ])
        agent = PolarisA2AAgent(resolver, "weather-agent", agent_factory=lambda card: agents.pop(0))
        await agent.reply("hello")
        first.state.context_id = "ctx-1"
        await agent.observe(Msg(name="user", role="user", content=[TextBlock(text="remember")]))
        self.assertIs(first, agent.agent)

        await agent.reply("hello")
        self.assertIs(second, agent.agent)
        self.assertIs(first.state, second.state)
        self.assertEqual("ctx-1", second.state.context_id)
        self.assertEqual(1, len(second.state.observed_context))

        # A different instance endpoint starts a fresh remote session.
        await agent.reply("hello")
        self.assertIs(third, agent.agent)
        self.assertIsNot(first.state, third.state)
        await agent.aclose()

    async def test_stream_retries_when_only_the_local_start_event_was_emitted(self):
        first = FakeAgent(
            "card-1",
            error=OSError("connection reset"),
            local_start_event=True,
        )
        second = FakeAgent("card-2", local_start_event=True)
        agents = [first, second]
        resolver = FakeResolver([
            resolved(native_card()), resolved(native_card(), instance_id="i-2"),
        ])
        async with PolarisA2AAgent(
            resolver,
            "weather-agent",
            agent_factory=lambda card: agents.pop(0),
        ) as agent:
            events = [event async for event in agent.reply_stream("hello")]
        self.assertEqual(
            1,
            sum(isinstance(event, ReplyStartEvent) for event in events),
        )
        self.assertEqual(2, resolver.resolve_calls)
        self.assertTrue(first.closed)
