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

"""Common A2A auto discovery: chain headers, ranking, pool, fallback and invocation."""

import asyncio
import functools

import httpx
import pytest
from polaris.pkg.model.agent_discovery import (
    AgentServicesSnapshot,
    AgentServiceSummary,
)
from polaris.pkg.model.error import ErrorCode, SDKError, ServerCode
from polaris.pkg.model.service import ServiceInstances
from polarismesh_specification.api.v1.service_manage import (
    response_pb2,
    service_pb2,
)

from polaris_ai.a2a._card import prepare_agent_card
from polaris_ai.a2a.auto_discovery import (
    STATUS_AUTH_REQUIRED,
    STATUS_CANDIDATE_EXPIRED,
    STATUS_CANDIDATE_UNAUTHORIZED,
    STATUS_CANDIDATE_UNAVAILABLE,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_HOP_LIMIT_EXCEEDED,
    STATUS_INPUT_REQUIRED,
    STATUS_INVOCATION_FAILED,
    STATUS_PENDING,
    STATUS_REQUEST_REJECTED,
    STATUS_REVALIDATION_FAILED,
    AgentCandidate,
    AutoDiscoveryRun,
    CandidatePool,
    HttpClientA2AInvoker,
    InvocationResult,
    PolarisAutoDiscovery,
    StaticAgentTarget,
    normalize_catalog_services,
    rank_services,
)
from polaris_ai.a2a.chain import (
    CHAIN_ID_HEADER,
    HOP_COUNT_HEADER,
    MAX_CHAIN_ID_LENGTH,
    MAX_HOPS_HEADER,
    A2AChainContext,
    A2AChainMiddleware,
    ChainHeaderError,
    ChainHopLimitError,
    parse_chain_headers,
)
from polaris_ai.a2a.resolver import ResolvedAgentCard


def async_test(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        return asyncio.run(func(*args, **kwargs))

    return wrapper


def snapshot(*services):
    return AgentServicesSnapshot(
        namespace="ns",
        catalog_revision="rev-1",
        services=tuple(
            AgentServiceSummary(namespace="ns", name=name, metadata=metadata or {})
            for name, metadata in services
        ),
    )


def card_dict(name="billing-refunds", version="1.0.0", host="127.0.0.1", port=8080,
              description="", skills=None):
    return {
        "name": name,
        "version": version,
        "description": description,
        "supportedInterfaces": [{
            "url": f"http://{host}:{port}/",
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
        }],
        "skills": skills or [],
    }


def instance_message(name="billing-refunds", version="1.0.0", host="127.0.0.1", port=8080,
                     instance_id="i-1", metadata=None):
    prepared = prepare_agent_card(card_dict(name, version, host, port))
    data = {
        "ai-agent-name": name,
        "ai-agent-card": prepared.payload,
        "ai-a2a-version": "1.0",
    }
    if metadata:
        data.update(metadata)
    return service_pb2.Instance(
        id={"value": instance_id},
        namespace={"value": "ns"},
        service={"value": name},
        host={"value": host},
        port={"value": 1},
        version={"value": version},
        weight={"value": 100},
        healthy={"value": True},
        metadata=data,
    )


def instances_response(name="billing-refunds", instances=None):
    response = response_pb2.DiscoverResponse(
        code={"value": ServerCode.ExecuteSuccess},
        type=1,
        service=service_pb2.Service(name={"value": name}, namespace={"value": "ns"}),
    )
    for item in instances or []:
        response.instances.add().CopyFrom(item)
    return ServiceInstances.new_from_discover_rsp(response)


class FakeDiscoveryAPI:
    def __init__(self, snapshots=None, instances=None):
        self.snapshots = list(snapshots or [snapshot(("billing-refunds", {}))])
        self.instances = list(instances or [instances_response(instances=[instance_message()])])
        self.calls = []

    async def async_get_agent_services(self, request):
        self.calls.append(("catalog", request.namespace))
        outcome = self.snapshots.pop(0) if len(self.snapshots) > 1 else self.snapshots[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def async_discover_agent_instances(self, request):
        self.calls.append(("instances", request.namespace, request.service))
        outcome = self.instances.pop(0) if len(self.instances) > 1 else self.instances[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class FakeInvoker:
    def __init__(self, result=None):
        self.sent = []
        self.result = result or InvocationResult(status=STATUS_COMPLETED, text="done", task_id="task-1")
        self.authorize = True
        self.authorize_error = None

    async def send(self, candidate_id, resolved, task, admission):
        self.sent.append((candidate_id, resolved, task, admission))
        if self.authorize:
            request = httpx.Request("POST", resolved.endpoint, headers={
                "x-polaris-agent-chain-id": "forged",
                "X-POLARIS-AGENT-HOP-COUNT": "99",
                "x-polaris-agent-max-hops": "99",
                "X-Custom": "keep",
            })
            admission.authorize(request)
            assert request.headers[CHAIN_ID_HEADER] == admission.outbound_chain.chain_id
            assert request.headers[HOP_COUNT_HEADER] == str(admission.outbound_chain.hop_count)
            assert request.headers[MAX_HOPS_HEADER] == str(admission.outbound_chain.max_hops)
            assert request.headers["x-custom"] == "keep"
        if self.authorize_error is not None:
            raise self.authorize_error
        return InvocationResult(
            candidate_id=candidate_id,
            status=self.result.status,
            reason=self.result.reason,
            text=self.result.text,
            task_id=self.result.task_id,
            message=self.result.message,
        )


def controller(api=None, invoker=None, **kwargs):
    api = api or FakeDiscoveryAPI()
    invoker = invoker or FakeInvoker()
    options = dict(namespace="ns", max_candidates=10, max_hops=3)
    options.update(kwargs)
    value = PolarisAutoDiscovery(api, invoker=invoker, **options)
    return value, api, invoker


def run_for(ctrl, task="help with billing refunds", *, hop_count=0, max_hops=None,
            static_matched=None, credential="cred"):
    chain = A2AChainContext("root-task", hop_count=hop_count,
                            max_hops=max_hops or ctrl.max_hops)
    return ctrl.new_run(task, chain=chain, credential=credential,
                        static_matched=static_matched)


def test_chain_round_trip_and_validation():
    chain = A2AChainContext("chain-1", 1, 3)
    headers = chain.headers()
    assert headers == {
        CHAIN_ID_HEADER: "chain-1",
        HOP_COUNT_HEADER: "1",
        MAX_HOPS_HEADER: "3",
    }
    parsed, found = parse_chain_headers(headers)
    assert found and parsed == chain
    assert parse_chain_headers({}) == (None, False)
    assert parse_chain_headers([(b"x-other", b"1")]) == (None, False)
    assert chain.next_hop().hop_count == 2
    with pytest.raises(ChainHopLimitError):
        A2AChainContext("chain-1", 3, 3).next_hop()
    assert chain.tightened(2).max_hops == 2
    assert chain.tightened(5).max_hops == 3
    # Tightening below the current hop clamps the chain instead of raising.
    clamped = A2AChainContext("chain-1", 3, 3).tightened(2)
    assert (clamped.hop_count, clamped.max_hops) == (2, 2)
    with pytest.raises(ChainHopLimitError):
        clamped.next_hop()
    with pytest.raises(ValueError):
        A2AChainContext(" chain", 0, 3).validate()
    with pytest.raises(ValueError):
        A2AChainContext("x" * (MAX_CHAIN_ID_LENGTH + 1), 0, 3).validate()
    with pytest.raises(ValueError):
        A2AChainContext("chain", 0, 6).validate()
    with pytest.raises(ValueError):
        A2AChainContext("chain", 4, 3).validate()
    for bad in (
        {CHAIN_ID_HEADER: "chain-1"},
        {CHAIN_ID_HEADER: "a", HOP_COUNT_HEADER: "0"},
        {CHAIN_ID_HEADER: "a", HOP_COUNT_HEADER: "x", MAX_HOPS_HEADER: "3"},
        {CHAIN_ID_HEADER: "a", HOP_COUNT_HEADER: "4", MAX_HOPS_HEADER: "3"},
        {CHAIN_ID_HEADER: "a", HOP_COUNT_HEADER: "0", MAX_HOPS_HEADER: "6"},
        {CHAIN_ID_HEADER: " a", HOP_COUNT_HEADER: "0", MAX_HOPS_HEADER: "3"},
    ):
        with pytest.raises(ChainHeaderError):
            parse_chain_headers(bad)
    duplicate = [
        (b"x-polaris-agent-chain-id", b"a"),
        (b"X-Polaris-Agent-Chain-ID", b"b"),
        (b"x-polaris-agent-hop-count", b"0"),
        (b"x-polaris-agent-max-hops", b"3"),
    ]
    with pytest.raises(ChainHeaderError):
        parse_chain_headers(duplicate)


@async_test
async def test_chain_middleware_rejects_missing_or_unverified_headers():
    seen = []

    async def app(scope, receive, send):
        seen.append(scope)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def call(middleware, headers):
        messages = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        await middleware({"type": "http", "method": "POST", "path": "/",
                          "headers": headers}, receive, send)
        return messages

    chain_headers = [(k.lower().encode(), v.encode())
                     for k, v in A2AChainContext("chain-1", 1, 3).headers().items()]
    messages = await call(A2AChainMiddleware(app, verify=lambda scope: None), chain_headers)
    assert messages[0]["status"] == 200
    assert seen[-1]["polaris_agent_chain"] == A2AChainContext("chain-1", 1, 3)

    messages = await call(A2AChainMiddleware(app), chain_headers)
    assert messages[0]["status"] == 401
    messages = await call(A2AChainMiddleware(app, require=True), [])
    assert messages[0]["status"] == 500
    messages = await call(A2AChainMiddleware(app, verify=lambda scope: None, require=True), [])
    assert messages[0]["status"] == 400

    def reject(scope):
        raise PermissionError("bad")

    messages = await call(A2AChainMiddleware(app, verify=reject), chain_headers)
    assert messages[0]["status"] == 401
    messages = await call(A2AChainMiddleware(app, verify=lambda scope: None),
                          [(b"x-polaris-agent-chain-id", b"only")])
    assert messages[0]["status"] == 400


def test_rank_services_is_deterministic_and_bounded():
    services = normalize_catalog_services(snapshot(
        ("billing-refunds", {}),
        ("order-status", {}),
        ("refund-helper", {}),
        ("退款助手", {}),
        ("other", {"ai-agent-description": "billing refunds"}),
    ))
    ranked = rank_services(services, "ns", "帮我办理退款 退款助手", 10)
    assert ranked[0].name == "退款助手"
    ranked = rank_services(services, "ns", "ｂｉｌｌｉｎｇ", 10)
    assert [item.name for item in ranked][0] == "billing-refunds"
    assert [item.name for item in rank_services(services, "ns", "billing refunds", 10)] == [
        "billing-refunds", "other",
    ]
    assert rank_services(services, "ns", "no-such-agent", 10) == []
    assert [item.name for item in rank_services(services, "ns", "refund", 1)] == ["billing-refunds"]
    excluded = rank_services(services, "ns", "billing-refunds", 10,
                             self_service="billing-refunds")
    assert all(item.name != "billing-refunds" for item in excluded)
    other_ns = rank_services(normalize_catalog_services(AgentServicesSnapshot(
        "other", "r", (AgentServiceSummary("other", "billing-refunds"),),
    )), "ns", "billing", 10)
    assert other_ns == []


def test_rank_services_prefers_current_run_tag_over_stale_services():
    tag = "run9f3a1c2b4d5e"
    current_billing = f"agentscope-billing-refunds-auto-{tag}-20261222110000000001"
    current_order = f"agentscope-order-status-auto-{tag}-20261222110000000002"
    services = normalize_catalog_services(snapshot(
        ("agentscope-billing-refunds-auto-20261222101826796334", {}),
        ("agentscope-order-status-auto-20261222101826796354", {}),
        (current_billing, {}),
        (current_order, {}),
    ))

    ranked = rank_services(
        services, "ns", f"help me refund order 123 {tag}", 10,
    )

    assert [item.name for item in ranked[:2]] == [current_billing, current_order]


def test_rank_services_ignores_substring_matches_inside_unrelated_name_tokens():
    tag = "52a7194a2945"
    current_billing = f"agentscope-billing-refunds-auto-{tag}-20261224145326757804"
    current_order = f"agentscope-order-status-auto-{tag}-20261224145326757825"
    stale_state_resume = "agentscope-a2a-state-resume-20261224145319723123"
    services = normalize_catalog_services(snapshot(
        (stale_state_resume, {}),
        (current_billing, {}),
        (current_order, {}),
    ))

    ranked = rank_services(
        services, "ns", f"help me refund order 123 {tag}", 10,
    )

    assert [item.name for item in ranked] == [current_billing, current_order]


def test_token_matching_respects_word_boundaries_and_word_form_prefixes():
    from polaris_ai.a2a.auto_discovery import _text_words, _token_matches_text

    def matches(token, text):
        return _token_matches_text(token, text, _text_words(text))

    assert not matches("me", "agentscope-a2a-state-resume-20261224145319723123")
    assert not matches("123", "agentscope-order-status-20261224145319723123")
    assert not matches("123", "123456")
    assert matches("refund", "agentscope-billing-refunds")
    assert matches("退款", "帮我办理退款")


def test_rank_services_keeps_the_documented_short_and_numeric_token_tradeoffs():
    services = normalize_catalog_services(snapshot(
        ("mongodb-cluster", {}),
        ("gpt4o-agent", {}),
        ("order-123456", {}),
        ("退款助手", {}),
    ))

    assert rank_services(services, "ns", "db", 10) == []
    assert rank_services(services, "ns", "gpt4", 10) == []
    assert rank_services(services, "ns", "123", 10) == []
    assert [item.name for item in rank_services(services, "ns", "退款", 10)] == ["退款助手"]


def test_candidate_pool_new_search_invalidates_old_ids_and_fallback_once():
    pool = CandidatePool()
    first = pool.begin()
    candidate = AgentCandidate("old", "ns", "a")
    assert pool.commit(first, [candidate], ("cred", "", ""))
    assert pool.lookup("old")[0] == candidate
    second = pool.begin()
    assert pool.lookup("old")[0] is None
    assert not pool.commit(first, [candidate], ("cred", "", ""))
    assert not pool.current(first)
    assert pool.can_fallback(second)
    assert pool.admit_fallback(second)
    assert not pool.can_fallback(second)
    assert not pool.admit_fallback(second)


@async_test
async def test_discover_returns_minimal_candidates_and_reads_local_snapshot():
    api = FakeDiscoveryAPI([snapshot(("billing-refunds", {}), ("order-status", {}))])
    ctrl, _, _ = controller(api=api)
    run = run_for(ctrl, task="refund order 123")
    result = await ctrl.discover(run, "billing refunds", None)
    payload = result.to_output()
    assert payload == {"candidates": [{
        "candidate_id": payload["candidates"][0]["candidate_id"],
        "name": "billing-refunds",
        "skills": [],
    }]}
    assert len(payload["candidates"][0]["candidate_id"]) > 8
    assert api.calls == [("catalog", "ns")]
    assert result.reason == ""
    empty = await ctrl.discover(run, "nothing relevant", None)
    assert empty.to_output() == {"candidates": [], "reason": "no_eligible_match"}
    with pytest.raises(ValueError):
        await ctrl.discover(run, "   ")
    with pytest.raises(ValueError):
        await ctrl.discover(run, "x" * 4097)
    with pytest.raises(ValueError):
        await ctrl.discover(run, "billing", 11)
    with pytest.raises(ValueError):
        await ctrl.discover(run, "billing", 0)


@async_test
async def test_discover_superseded_search_returns_empty_result():
    import asyncio

    gate = asyncio.Event()
    api = FakeDiscoveryAPI()

    async def slow_get(request):
        await gate.wait()
        return snapshot(("billing-refunds", {}))

    api.async_get_agent_services = slow_get
    ctrl, _, _ = controller(api=api)
    run = run_for(ctrl)
    first = asyncio.create_task(ctrl.discover(run, "billing"))
    await asyncio.sleep(0)
    second = asyncio.create_task(ctrl.discover(run, "billing"))
    await asyncio.sleep(0)
    gate.set()
    first_result, second_result = await asyncio.gather(first, second)
    assert second_result.candidates
    assert first_result.candidates == ()
    assert first_result.reason == "search_superseded"


@async_test
async def test_static_match_hides_tools_and_blocks_direct_calls():
    api = FakeDiscoveryAPI()
    ctrl, _, _ = controller(
        api=api, static_target_matcher=lambda task: "static" in task,
    )
    matched = run_for(ctrl, task="use static target")
    assert matched.static_matched
    with pytest.raises(PermissionError):
        await ctrl.discover(matched, "billing")
    with pytest.raises(PermissionError):
        await ctrl.invoke(matched, "candidate", "task")
    assert api.calls == []
    assert ctrl.metrics.snapshot()  # static-match counter recorded


@async_test
async def test_catalog_errors_map_to_reasons_and_do_not_skip_checks():
    for error, visible in (
        (SDKError(ErrorCode.ErrCodeUnauthorized, "denied"), "permission_denied"),
        (SDKError(ErrorCode.ErrCodeInvalidResponse, "bad"), "invalid_catalog"),
        (SDKError(ErrorCode.ErrCodeRequestLimit, "limit"), "rate_limited"),
        (SDKError(ErrorCode.ErrCodeAPIInvalidArgument, "bad args"), "invalid_request"),
        (SDKError(ErrorCode.ErrCodeInvalidStateError, "closed"), "discovery_closed"),
        (SDKError(ErrorCode.ErrCodeRequestLimit, "too many", reason="catalog_too_large"),
         "catalog_too_large"),
    ):
        api = FakeDiscoveryAPI([error])
        fallback_calls = []
        ctrl, _, _ = controller(
            api=api,
            static_fallback=lambda task: fallback_calls.append(task) or StaticAgentTarget("ns", "fallback"),
        )
        run = run_for(ctrl)
        result = await ctrl.discover(run, "billing")
        assert result.to_output() == {"candidates": [], "reason": visible}
        assert fallback_calls == []
        assert ctrl.invoker.sent == []


@async_test
async def test_temporary_catalog_error_uses_static_fallback_once_with_root_task():
    api = FakeDiscoveryAPI(
        [SDKError(ErrorCode.ErrCodeNetworkError, "offline")],
        instances=[instances_response(
            name="fallback-agent", instances=[instance_message(name="fallback-agent")],
        )],
    )
    invoker = FakeInvoker()
    fallback_tasks = []
    ctrl, _, _ = controller(
        api=api, invoker=invoker,
        static_fallback=lambda task: fallback_tasks.append(task) or StaticAgentTarget("ns", "fallback-agent"),
    )
    run = run_for(ctrl, task="原始任务 refund order 123", credential="cred")
    result = await ctrl.discover(run, "model rewritten query")
    payload = result.to_output()
    assert payload["reason"] == "static_fallback"
    assert payload["candidates"] == []
    assert payload["fallback"]["status"] == "completed"
    assert payload["fallback"]["text"] == "done"
    assert "candidate_id" not in payload["fallback"]
    assert fallback_tasks == ["原始任务 refund order 123"]
    assert len(invoker.sent) == 1
    assert invoker.sent[0][2] == "原始任务 refund order 123"
    assert invoker.sent[0][3].outbound_chain.hop_count == 1
    assert [call[0] for call in api.calls] == ["catalog", "instances"]

    # A second fallback in the same root reply is not allowed.
    again = await ctrl.discover(run, "billing")
    assert again.to_output() == {"candidates": [], "reason": "discovery_unavailable"}
    assert len(invoker.sent) == 1
    assert len(fallback_tasks) == 1


@async_test
async def test_temporary_catalog_error_without_fallback_is_discovery_unavailable():
    for error in (
        SDKError(ErrorCode.ErrCodeNetworkError, "offline"),
        SDKError(ErrorCode.ErrCodeAPITimeoutError, "timeout"),
        SDKError(ErrorCode.ErrCodeAgentDiscoveryUnsupported, "old server"),
    ):
        api = FakeDiscoveryAPI([error])
        ctrl, _, _ = controller(api=api)
        run = run_for(ctrl)
        result = await ctrl.discover(run, "billing")
        assert result.to_output() == {"candidates": [], "reason": "discovery_unavailable"}
        assert result.internal_reason in (
            "discovery_unavailable", "discovery_timeout", "discovery_unsupported",
        )


@async_test
async def test_invoke_checks_candidate_generation_credentials_and_budget():
    api = FakeDiscoveryAPI([snapshot(("billing-refunds", {}))])
    invoker = FakeInvoker()
    ctrl, _, _ = controller(api=api, invoker=invoker)
    run = run_for(ctrl)
    found = await ctrl.discover(run, "billing")
    candidate_id = found.candidates[0].candidate_id

    missing = await ctrl.invoke(run, "unknown", "task")
    assert missing.status == STATUS_CANDIDATE_EXPIRED

    other_credential = run_for(ctrl, credential="other")
    other_credential.pool = run.pool
    unauthorized = await ctrl.invoke(other_credential, candidate_id, "task")
    assert unauthorized.status == STATUS_CANDIDATE_UNAUTHORIZED
    assert [call[0] for call in api.calls] == ["catalog"]

    at_limit = run_for(ctrl, hop_count=3)
    at_limit.pool = run.pool
    limited = await ctrl.invoke(at_limit, candidate_id, "task")
    assert limited.status == STATUS_HOP_LIMIT_EXCEEDED
    assert [call[0] for call in api.calls] == ["catalog"]

    ok = await ctrl.invoke(run, candidate_id, "do refund")
    assert ok.status == STATUS_COMPLETED
    assert ok.candidate_id == candidate_id
    assert [call[0] for call in api.calls] == ["catalog", "instances"]
    _, resolved, task, admission = invoker.sent[0]
    assert resolved.card.name == "billing-refunds"
    assert task == "do refund"
    assert admission.outbound_chain.hop_count == 1
    # The next search invalidates the ID without checking instances.
    await ctrl.discover(run, "order")
    expired = await ctrl.invoke(run, candidate_id, "do refund")
    assert expired.status == STATUS_CANDIDATE_EXPIRED
    assert [call[0] for call in api.calls].count("instances") == 1


@async_test
async def test_invoke_maps_instance_errors_and_filters_unusable_instances():
    api = FakeDiscoveryAPI([snapshot(("billing-refunds", {}))])
    ctrl, _, _ = controller(api=api)
    run = run_for(ctrl)
    candidate_id = (await ctrl.discover(run, "billing")).candidates[0].candidate_id

    api.instances = [SDKError(ErrorCode.ErrCodeUnauthorized, "denied")]
    result = await ctrl.invoke(run, candidate_id, "task")
    assert result.status == STATUS_CANDIDATE_UNAUTHORIZED

    api.instances = [SDKError(ErrorCode.ErrCodeServerError, "missing",
                              server_code=ServerCode.NotFoundService)]
    result = await ctrl.invoke(run, candidate_id, "task")
    assert result.status == STATUS_CANDIDATE_UNAVAILABLE

    api.instances = [SDKError(ErrorCode.ErrCodeAPITimeoutError, "timeout")]
    result = await ctrl.invoke(run, candidate_id, "task")
    assert result.status == STATUS_REVALIDATION_FAILED
    assert result.reason == "discovery_timeout"

    api.instances = [instances_response(instances=[])]
    result = await ctrl.invoke(run, candidate_id, "task")
    assert result.status == STATUS_CANDIDATE_UNAVAILABLE

    protected = instance_message(instance_id="protected", metadata={"internal-empty-protection": "true"})
    unhealthy = instance_message(instance_id="unhealthy")
    unhealthy.healthy.value = False
    isolated = instance_message(instance_id="isolated")
    isolated.isolate.value = True
    wrong_name = instance_message(name="other-name", instance_id="wrong")
    api.instances = [instances_response(instances=[protected, unhealthy, isolated, wrong_name])]
    result = await ctrl.invoke(run, candidate_id, "task")
    assert result.status == STATUS_CANDIDATE_UNAVAILABLE
    assert ctrl.invoker.sent == []


class RecordingMetrics:
    def __init__(self):
        self.calls = []

    def inc(self, name, **labels):
        self.calls.append((name, labels))


@async_test
async def test_invoke_counts_one_invocation_metric_per_call():
    api = FakeDiscoveryAPI([snapshot(("billing-refunds", {}))])
    metrics = RecordingMetrics()
    ctrl, _, _ = controller(api=api, metrics=metrics)
    run = run_for(ctrl)
    candidate_id = (await ctrl.discover(run, "billing")).candidates[0].candidate_id
    api.instances = [instances_response(instances=[])]
    result = await ctrl.invoke(run, candidate_id, "task")
    assert result.status == STATUS_CANDIDATE_UNAVAILABLE
    counted = [labels for name, labels in metrics.calls
               if name == "a2a_auto_discovery_invocation_total"]
    assert counted == [{"namespace": "ns", "status": STATUS_CANDIDATE_UNAVAILABLE}]


@async_test
async def test_upstream_chain_at_its_limit_reports_hop_limit_instead_of_raising():
    api = FakeDiscoveryAPI([snapshot(("billing-refunds", {}))])
    ctrl, _, _ = controller(api=api, max_hops=2)
    run = run_for(ctrl)
    candidate_id = (await ctrl.discover(run, "billing")).candidates[0].candidate_id
    upstream = run_for(ctrl, hop_count=3, max_hops=3)
    upstream.pool = run.pool
    result = await ctrl.invoke(upstream, candidate_id, "task")
    assert result.status == STATUS_HOP_LIMIT_EXCEEDED
    assert [call[0] for call in api.calls] == ["catalog"]


@async_test
async def test_run_self_service_excludes_the_coordinator():
    api = FakeDiscoveryAPI([snapshot(("coordinator", {}), ("billing-refunds", {}))])
    ctrl, _, _ = controller(api=api)
    chain = A2AChainContext("root-task", hop_count=0, max_hops=ctrl.max_hops)
    run = ctrl.new_run("refund order", chain=chain, self_service="coordinator")
    found = await ctrl.discover(run, "coordinator billing")
    assert [item.service for item in found.candidates] == ["billing-refunds"]


def test_short_service_name_needs_a_whole_word_in_the_query():
    from polaris_ai.a2a.auto_discovery import _CatalogService, _query_features, _score_candidate

    short = _CatalogService(namespace="ns", name="ai", description="")
    assert _score_candidate(_query_features("please send an email to the customer"), short) == 0
    assert _score_candidate(_query_features("please use ai for this"), short) == 500


@async_test
async def test_invoke_result_statuses_and_admission_gating():
    api = FakeDiscoveryAPI([snapshot(("billing-refunds", {}))])
    for status in (STATUS_INPUT_REQUIRED, STATUS_AUTH_REQUIRED, STATUS_PENDING, STATUS_FAILED):
        invoker = FakeInvoker(InvocationResult(status=status, text="x"))
        ctrl, _, _ = controller(api=api, invoker=invoker)
        run = run_for(ctrl)
        candidate_id = (await ctrl.discover(run, "billing")).candidates[0].candidate_id
        result = await ctrl.invoke(run, candidate_id, "task")
        assert result.status == status


def test_http_invoker_uses_single_send_bounded_response_and_chain_headers(monkeypatch):
    from examples.agentscope.a2a.provider.server import create_server

    async def run():
        app, card = create_server("echo-agent", "http://127.0.0.1/")
        captured = {}

        async def recording_app(scope, receive, send):
            captured.setdefault("headers", []).append(dict(scope.get("headers", [])))
            await app(scope, receive, send)

        monkeypatch.setattr(
            "polaris_ai.a2a.auto_discovery.httpx.AsyncHTTPTransport",
            lambda: httpx.ASGITransport(app=recording_app),
        )
        prepared = prepare_agent_card(card)
        interface = prepared.card.supported_interfaces[0]
        resolved = ResolvedAgentCard(
            instance_id="i-1", host="127.0.0.1", port=1, version=card.version,
            card=prepared.card, card_json=prepared.payload, a2a_version="1.0",
            interface=interface,
        )
        invoker = HttpClientA2AInvoker()

        class Gate:
            deadline = None
            response_status = None
            outbound_chain = A2AChainContext("chain-1", 1, 3)

            def authorize(self, request):
                for name in (CHAIN_ID_HEADER, HOP_COUNT_HEADER, MAX_HOPS_HEADER):
                    for key in [key for key in list(request.headers.keys())
                                if key.lower() == name.lower()]:
                        del request.headers[key]
                for name, value in self.outbound_chain.headers().items():
                    request.headers[name] = value

        result = await invoker.send("cand-1", resolved, "hello", Gate())
        assert result.status == STATUS_COMPLETED
        assert result.text == "Echo: hello"
        headers = dict(captured["headers"][0])
        assert headers[b"x-polaris-agent-chain-id"] == b"chain-1"
        assert headers[b"x-polaris-agent-hop-count"] == b"1"
        assert headers[b"x-polaris-agent-max-hops"] == b"3"

    import asyncio
    asyncio.run(run())


def test_http_invoker_maps_http_rejection_and_stops_after_one_send(monkeypatch):
    import asyncio

    from polaris_ai.a2a.auto_discovery import _SendAdmission

    async def run():
        calls = []

        async def unauthorized_app(scope, receive, send):
            calls.append(scope)
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b'{"error":"denied"}'})

        monkeypatch.setattr(
            "polaris_ai.a2a.auto_discovery.httpx.AsyncHTTPTransport",
            lambda: httpx.ASGITransport(app=unauthorized_app),
        )
        prepared = prepare_agent_card(card_dict("echo-agent"))
        resolved = ResolvedAgentCard(
            instance_id="i-1", host="127.0.0.1", port=1, version="1.0.0",
            card=prepared.card, card_json=prepared.payload, a2a_version="1.0",
            interface=prepared.card.supported_interfaces[0],
        )
        chain = A2AChainContext("chain-1", 0, 3)
        run_state = AutoDiscoveryRun("ns", "task", chain=chain, credential="cred")
        admission = _SendAdmission(run_state, None, chain.next_hop(), None)
        result = await HttpClientA2AInvoker().send("cand-1", resolved, "hello", admission)
        assert result.status == STATUS_REQUEST_REJECTED
        assert len(calls) == 1
        with pytest.raises(Exception):
            admission.authorize(httpx.Request("POST", resolved.endpoint))

    asyncio.run(run())


@async_test
async def test_http_invoker_consumes_direct_message_and_task_states():
    from a2a.types import (
        Artifact,
        Message,
        Part,
        Role,
        StreamResponse,
        Task,
        TaskState,
        TaskStatus,
        TaskStatusUpdateEvent,
    )

    class FakeClient:
        def __init__(self, responses):
            self.responses = responses

        async def send_message(self, request, *, context=None):
            del request, context
            for item in self.responses:
                yield item

    invoker = HttpClientA2AInvoker()

    async def consume(responses):
        return await invoker._consume("cand", FakeClient(responses), object(), None)

    message = StreamResponse(message=Message(
        message_id="m-1", role=Role.ROLE_AGENT, parts=[Part(text="reply text")],
    ))
    result = await consume([message])
    assert (result.status, result.text) == (STATUS_COMPLETED, "reply text")

    task = StreamResponse(task=Task(
        id="task-1",
        status=TaskStatus(
            state=TaskState.TASK_STATE_COMPLETED,
            message=Message(parts=[Part(text="status text")]),
        ),
        artifacts=[Artifact(parts=[Part(text="artifact text")])],
    ))
    result = await consume([task])
    assert result.status == STATUS_COMPLETED
    assert result.task_id == "task-1"
    assert "artifact text" in result.text and "status text" in result.text

    for state, status in (
        (TaskState.TASK_STATE_INPUT_REQUIRED, STATUS_INPUT_REQUIRED),
        (TaskState.TASK_STATE_AUTH_REQUIRED, STATUS_AUTH_REQUIRED),
        (TaskState.TASK_STATE_FAILED, STATUS_FAILED),
        (TaskState.TASK_STATE_REJECTED, STATUS_FAILED),
        (TaskState.TASK_STATE_CANCELED, STATUS_FAILED),
        (TaskState.TASK_STATE_WORKING, STATUS_PENDING),
        (TaskState.TASK_STATE_SUBMITTED, STATUS_PENDING),
    ):
        result = await consume([StreamResponse(task=Task(
            id="task-2", status=TaskStatus(state=state),
        ))])
        assert result.status == status, state

    result = await consume([StreamResponse(status_update=TaskStatusUpdateEvent(
        task_id="task-3", status=TaskStatus(state=TaskState.TASK_STATE_WORKING),
    ))])
    assert result.status == STATUS_PENDING
    assert result.task_id == "task-3"

    result = await consume([StreamResponse()])
    assert result.status == STATUS_INVOCATION_FAILED

    huge = "x" * (128 * 1024 + 10)
    result = await consume([StreamResponse(message=Message(
        message_id="m-2", role=Role.ROLE_AGENT, parts=[Part(text=huge)],
    ))])
    assert result.status == STATUS_COMPLETED
    assert len(result.text.encode("utf-8")) == 128 * 1024
    assert result.message == "remote Agent response was truncated"


@async_test
async def test_run_credential_changes_and_deadline():
    import time

    api = FakeDiscoveryAPI([snapshot(("billing-refunds", {}))])
    ctrl, _, _ = controller(api=api)
    run = run_for(ctrl)
    run.deadline = time.monotonic() - 1
    result = await ctrl.discover(run, "billing")
    assert result.to_output()["reason"] == "discovery_unavailable"


def test_rank_skips_runs_only_services_before_top_k():
    services = normalize_catalog_services(snapshot(
        ("orders", {"ai-agent-protocols": "langgraph"}),
        ("orders-dual", {"ai-agent-protocols": " LangGraph , A2A "}),
        ("orders-legacy", {}),
    ))
    ranked = rank_services(services, "ns", "orders", 2)
    assert {item.name for item in ranked} == {"orders-dual", "orders-legacy"}


@async_test
async def test_dynamic_discovery_skips_runs_only_replicas():
    native = instance_message(instance_id="native")
    del native.metadata["ai-agent-card"]
    del native.metadata["ai-a2a-version"]
    api = FakeDiscoveryAPI(
        [snapshot(("billing-refunds", {}))],
        instances=[instances_response(instances=[native, instance_message(instance_id="dual")])],
    )
    ctrl, _, invoker = controller(api=api)
    run = run_for(ctrl)
    found = await ctrl.discover(run, "billing refunds")
    result = await ctrl.invoke(run, found.candidates[0].candidate_id, "help with billing refunds")
    assert result.status == STATUS_COMPLETED
    assert invoker.sent[0][1].instance_id == "dual"


@pytest.mark.parametrize("binding, streaming, operation", [
    ("JSONRPC", False, "SendMessage"),
    ("JSONRPC", True, "SendStreamingMessage"),
    ("HTTP+JSON", False, "SendMessage"),
    ("HTTP+JSON", True, "SendStreamingMessage"),
])
def test_invoker_records_one_actual_send_with_registered_instance(monkeypatch, binding, streaming, operation):
    from polaris.pkg.model.service import InstanceType, RetStatus

    from examples.agentscope.a2a.provider.server import create_server
    from polaris_ai.a2a.resolver import select_interface
    from tests.test_mcp import FakeReporter

    async def check():
        app, card = create_server("echo", "http://127.0.0.1:8080/", multi_protocol=True)
        prepared = prepare_agent_card(card)
        prepared.card.capabilities.streaming = streaming
        resolved = ResolvedAgentCard(
            instance_id="instance", host=prepared.host, port=1, version=card.version,
            card=prepared.card, card_json=prepared.payload, a2a_version=prepared.a2a_version,
            interface=select_interface(prepared.card, prepared.a2a_version, binding),
        )
        requests = []

        async def record(scope, receive, send):
            requests.append(scope["method"])
            await app(scope, receive, send)

        monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda: httpx.ASGITransport(app=record))
        reporter = FakeReporter()
        result = await HttpClientA2AInvoker(reporter=reporter).send_static(
            resolved, "hello", A2AChainContext("chain-1", 0, 3),
        )
        assert result.status == STATUS_COMPLETED
        (report,) = reporter.calls
        assert requests == ["POST"]
        assert report["instance_type"] == InstanceType.A2A
        assert report["port"] == 1 and report["host"] == "127.0.0.1"
        assert report["method"] == operation
        assert report["http_status"] == 200 and report["ret_status"] == RetStatus.RetSuccess
        assert report["delay_ns"] > 0

    asyncio.run(check())


@pytest.mark.parametrize("failure, code", [("read_timeout", 0), ("cancel", 0), ("http", 503)])
def test_invoker_reports_failures_and_closes_transport(monkeypatch, failure, code):
    from polaris.pkg.model.service import RetStatus

    from tests.test_mcp import FakeReporter

    async def check():
        entered = asyncio.Event()

        class Transport(httpx.AsyncBaseTransport):
            closed = False

            async def handle_async_request(self, request):
                entered.set()
                if failure == "read_timeout":
                    raise httpx.ReadTimeout("read deadline", request=request)
                if failure == "cancel":
                    await asyncio.Future()
                return httpx.Response(503, json={"detail": "unavailable"})

            async def aclose(self):
                self.closed = True

        transport = Transport()
        monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda: transport)
        prepared = prepare_agent_card(card_dict("echo"))
        resolved = ResolvedAgentCard(
            instance_id="instance", host=prepared.host, port=1, version=prepared.card.version,
            card=prepared.card, card_json=prepared.payload, a2a_version=prepared.a2a_version,
            interface=prepared.card.supported_interfaces[0],
        )
        reporter = FakeReporter()
        invoker = HttpClientA2AInvoker(reporter=reporter)
        send = asyncio.create_task(invoker.send_static(resolved, "hello", A2AChainContext("chain-1", 0, 3)))
        if failure == "cancel":
            await entered.wait()
            send.cancel()
            with pytest.raises(asyncio.CancelledError):
                await send
        else:
            assert (await send).status == STATUS_INVOCATION_FAILED
        assert transport.closed
        (report,) = reporter.calls
        assert report["http_status"] == code
        assert report["ret_status"] == {
            "read_timeout": RetStatus.RetTimeout, "cancel": RetStatus.RetUnknown,
            "http": RetStatus.RetFail,
        }[failure]

    asyncio.run(check())
