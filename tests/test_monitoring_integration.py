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

"""Unit coverage for deterministic monitoring verification and cloud helpers."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import patch

import httpx
import psutil

from examples.agentscope.monitoring.caller import (
    NonStreamingResolverView,
    build_caller_configuration,
)
from examples.agentscope.monitoring.scenario import (
    MCP_PROTOCOL_VERSION,
    ScenarioA2AMiddleware,
    ScenarioMCPMiddleware,
    a2a_scenario_from_body,
    create_scenario_a2a_app,
    create_scenario_mcp_server,
    mcp_scenario_from_body,
)
from integration.monitoring import cleanup as monitoring_cleanup
from integration.monitoring import run as monitoring_run
from integration.monitoring.assertions import (
    V2_METRICS,
    expected_series,
    merge_pull_windows,
    merge_push_batches,
    verify_metrics,
)
from integration.monitoring.relay import PushRelay
from integration.monitoring.run import (
    _load_receipts,
    _validate_accepted,
    _validate_call_report,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels_text(labels: dict[str, str]) -> str:
    return "{" + ",".join(
        f'{key}="{_escape(value)}"' for key, value in sorted(labels.items())
    ) + "}"


def _series_labels(
    item,
    namespace: str,
    *,
    push: bool,
) -> dict[str, str]:
    labels = {
        "callee_namespace": namespace,
        "callee_service": item.service,
        "callee_method": item.method,
        "callee_tool": item.tool,
        "callee_instance": f"10.0.0.1:{18080 if item.instance_type == 'agent' else 18081}",
        "callee_result_code": str(item.code),
        "callee_result": item.result,
        "caller_labels": "__NULL__",
        "caller_namespace": "__NULL__",
        "caller_service": "__NULL__",
        "caller_ip": "10.0.0.2",
    }
    if not push:
        labels["callee_instance_type"] = item.instance_type
    return labels


def _metric_lines(
    item,
    namespace: str,
    *,
    push: bool,
    values: dict[str, float] | None = None,
) -> list[str]:
    if values is None:
        if item.duration_mode == "single":
            durations = [5.5]
        else:
            durations = [2.5, 8.5]
        values = {
            "upstream_rq_total": item.total,
            "upstream_rq_success": item.success,
            "upstream_rq_4xx": item.status_4xx,
            "upstream_rq_5xx": item.status_5xx,
            "upstream_rq_timeout": sum(durations),
            "upstream_rq_max_timeout": max(durations),
            "upstream_rq_min_timeout": min(durations),
        }
    base = _series_labels(item, namespace, push=push)
    lines = []
    for metric in V2_METRICS:
        labels = dict(base)
        if not push:
            labels["metric_name"] = metric
        lines.append(f"{metric}{_labels_text(labels)} {values[metric]}")
    return lines


def _scenario_text(
    scenario: str,
    namespace: str,
    agent_service: str,
    mcp_service: str,
    *,
    push: bool = False,
    instance_type: str = "",
    item_filter=None,
) -> str:
    items = expected_series(
        scenario,
        agent_service,
        mcp_service,
        instance_type=instance_type,
    )
    lines = []
    for item in items:
        if item_filter is not None and not item_filter(item):
            continue
        lines.extend(_metric_lines(item, namespace, push=push))
    return "\n".join(lines) + "\n"


class MonitoringAssertionTests(TestCase):
    namespace = "monitoring-test"
    agent = "monitored-agent"
    mcp = "monitored-mcp"

    def test_pull_success_and_mixed_exact_series(self):
        success = _scenario_text("success", self.namespace, self.agent, self.mcp)
        self.assertEqual(
            4,
            verify_metrics(
                success,
                scenario="success",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
            ),
        )
        mixed = _scenario_text("mixed", self.namespace, self.agent, self.mcp)
        self.assertEqual(
            8,
            verify_metrics(
                mixed,
                scenario="mixed",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
            ),
        )

    def test_push_body_requires_type_and_metric_name_absence(self):
        agent_text = _scenario_text(
            "mixed", self.namespace, self.agent, self.mcp,
            push=True, instance_type="agent",
        )
        self.assertEqual(
            4,
            verify_metrics(
                agent_text,
                scenario="mixed",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
                push=True,
                instance_type="agent",
            ),
        )
        mcp_text = _scenario_text(
            "mixed", self.namespace, self.agent, self.mcp,
            push=True, instance_type="mcp",
        )
        self.assertEqual(
            4,
            verify_metrics(
                mcp_text,
                scenario="mixed",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
                push=True,
                instance_type="mcp",
            ),
        )
        with self.assertRaisesRegex(AssertionError, "unexpectedly contains labels"):
            verify_metrics(
                agent_text.replace(
                    'callee_service="monitored-agent"',
                    'callee_service="monitored-agent",callee_instance_type="agent"',
                    1,
                ),
                scenario="mixed",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
                push=True,
                instance_type="agent",
            )

    def test_rejects_multiple_caller_dimensions_with_a_clear_error(self):
        success = _scenario_text("success", self.namespace, self.agent, self.mcp)
        two_callers = success.replace(
            'caller_service="__NULL__"',
            'caller_service="caller-b"',
            1,
        )
        with self.assertRaisesRegex(AssertionError, "supports a single caller"):
            verify_metrics(
                two_callers,
                scenario="success",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
            )

    def test_pull_ignores_internal_microservice_series(self):
        mixed = _scenario_text("mixed", self.namespace, self.agent, self.mcp)
        internal_labels = {
            "callee_namespace": "Polaris",
            "callee_service": "polaris.discover",
            "callee_method": "getServiceContract",
            "callee_tool": "",
            "callee_instance": "10.0.0.9:8091",
            "callee_instance_type": "microservice",
            "callee_result_code": "0",
            "callee_result": "success",
            "caller_labels": "__NULL__",
            "caller_namespace": "__NULL__",
            "caller_service": "__NULL__",
            "caller_ip": "10.0.0.2",
        }
        internal_lines = []
        for metric in V2_METRICS:
            labels = dict(internal_labels, metric_name=metric)
            internal_lines.append(f"{metric}{_labels_text(labels)} 1")
        self.assertEqual(
            8,
            verify_metrics(
                "\n".join(internal_lines + mixed.splitlines()) + "\n",
                scenario="mixed",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
            ),
        )

    def test_rejects_wrong_values_labels_and_durations(self):
        mixed = _scenario_text("mixed", self.namespace, self.agent, self.mcp)
        wrong_count_lines = []
        changed = False
        for line in mixed.splitlines():
            if (
                not changed
                and line.startswith("upstream_rq_4xx{")
                and 'callee_result_code="403"' in line
            ):
                prefix = line.rsplit(" ", 1)[0]
                line = f"{prefix} 0"
                changed = True
            wrong_count_lines.append(line)
        self.assertTrue(changed)
        with self.assertRaisesRegex(AssertionError, "upstream_rq_4xx"):
            verify_metrics(
                "\n".join(wrong_count_lines) + "\n",
                scenario="mixed",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
            )
        with self.assertRaisesRegex(AssertionError, "missing labels"):
            verify_metrics(
                mixed.replace('callee_tool="search",', "", 1),
                scenario="mixed",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
            )
        # Replace the first multi-call max/min pair with equal durations.
        lines = mixed.splitlines()
        for index, line in enumerate(lines):
            if line.startswith("upstream_rq_total{") and line.endswith(" 2"):
                for offset, metric in ((4, "upstream_rq_timeout"),
                                       (5, "upstream_rq_max_timeout"),
                                       (6, "upstream_rq_min_timeout")):
                    prefix = lines[index + offset].rsplit(" ", 1)[0]
                    value = 5.0 if metric != "upstream_rq_timeout" else 10.0
                    lines[index + offset] = f"{prefix} {value}"
                break
        with self.assertRaisesRegex(AssertionError, "multi-call max must exceed min"):
            verify_metrics(
                "\n".join(lines) + "\n",
                scenario="mixed",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
            )

    def test_merge_pull_windows_sums_counts_and_keeps_max_min(self):
        items = expected_series("mixed", self.agent, self.mcp)
        first = []
        second = []
        for index, item in enumerate(items):
            target = first if index < 4 else second
            target.extend(_metric_lines(item, self.namespace, push=False))
        merged = merge_pull_windows(["\n".join(first) + "\n", "\n".join(second) + "\n"])
        self.assertEqual(
            8,
            verify_metrics(
                merged,
                scenario="mixed",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
            ),
        )

        multi = next(item for item in items if item.duration_mode == "multi")
        one_call = {
            "upstream_rq_total": 1,
            "upstream_rq_success": 1,
            "upstream_rq_4xx": 0,
            "upstream_rq_5xx": 0,
            "upstream_rq_timeout": 2.5,
            "upstream_rq_max_timeout": 2.5,
            "upstream_rq_min_timeout": 2.5,
        }
        other_call = dict(one_call)
        other_call.update({
            "upstream_rq_timeout": 8.5,
            "upstream_rq_max_timeout": 8.5,
            "upstream_rq_min_timeout": 8.5,
        })
        window_one = "\n".join(_metric_lines(
            multi, self.namespace, push=False, values=one_call,
        )) + "\n"
        window_two = "\n".join(_metric_lines(
            multi, self.namespace, push=False, values=other_call,
        )) + "\n"
        merged_single = merge_pull_windows([window_one, window_two])
        self.assertRegex(merged_single, r"upstream_rq_total\{[^}]+\} 2\n")
        self.assertRegex(merged_single, r"upstream_rq_timeout\{[^}]+\} 11\n")
        self.assertRegex(merged_single, r"upstream_rq_max_timeout\{[^}]+\} 8\.5\n")
        self.assertRegex(merged_single, r"upstream_rq_min_timeout\{[^}]+\} 2\.5\n")

    def test_merge_push_batches_preserves_push_label_shape(self):
        batches = []
        for instance_type in ("agent", "mcp"):
            items = expected_series(
                "success", self.agent, self.mcp, instance_type=instance_type,
            )
            lines = []
            for item in items:
                lines.extend(_metric_lines(item, self.namespace, push=True))
            batches.append("\n".join(lines) + "\n")
        merged = merge_push_batches(batches)
        self.assertNotIn("callee_instance_type", merged)
        self.assertNotIn("metric_name", merged)
        self.assertEqual(
            2,
            verify_metrics(
                batches[0],
                scenario="success",
                namespace=self.namespace,
                agent_service=self.agent,
                mcp_service=self.mcp,
                push=True,
                instance_type="agent",
            ),
        )


class MonitoringRunLifecycleTests(TestCase):
    def _args(self, *extra):
        return monitoring_run.validate_args(monitoring_run.parser().parse_args([
            "--polaris-server", "127.0.0.1:8091",
            "--namespace", "monitoring-test",
            "--mode", "pull",
            "--run-id", "run-1",
            *extra,
        ]))

    def test_call_report_state_fails_before_metric_verification(self):
        _validate_call_report({
            "drained": True,
            "dropped": 0,
            "delivered": 4,
            "stream_errors": 0,
            "update_failures": {},
        })
        for report, expected in (
            (None, "delivery state"),
            ({"drained": False}, "did not drain"),
            ({"drained": True, "dropped": 1, "delivered": 3}, "lost"),
            ({"drained": True, "delivered": 3, "update_failures": {"X": 1}},
             "failed to update"),
            ({"drained": True, "delivered": 0}, "delivered no results"),
        ):
            with self.subTest(report=report):
                with self.assertRaisesRegex(RuntimeError, expected):
                    _validate_call_report(report)

    def test_signal_termination_cleans_resources_and_writes_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            run_dir.mkdir()
            state = {
                "namespace": "monitoring-test",
                "run_id": "owner-1",
                "owner": "polaris-python-ai-monitoring",
                "agent": {"namespace": "monitoring-test", "name": "agent"},
                "mcp": {"namespace": "monitoring-test", "name": "mcp"},
            }
            prepared = []
            cleaned = []

            def prepare(_console, _namespace, ownership_id, agent, mcp, **_kwargs):
                prepared.append((ownership_id, agent, mcp))
                return state

            def terminate(*_args, **_kwargs):
                raise monitoring_run._SignalTermination(signal.SIGTERM)

            with patch.object(monitoring_run, "local_host", return_value="127.0.0.1"), \
                    patch.object(monitoring_run, "ConsoleClient", return_value=object()), \
                    patch.object(monitoring_run, "prepare_resources", side_effect=prepare), \
                    patch.object(monitoring_run, "start_child", side_effect=terminate), \
                    patch.object(
                        monitoring_run,
                        "cleanup_resources",
                        side_effect=lambda *_args, **_kwargs: cleaned.append(True)
                        or {"ok": True, "remaining": [], "errors": []},
                    ), \
                    patch.object(
                        monitoring_run,
                        "_finalize_interrupted_run",
                        side_effect=AssertionError("must not finalize an internal signal"),
                    ):
                code = monitoring_run.execute(
                    self._args("--ownership-id", "owner-1"), run_dir, "run-1",
                )

            self.assertEqual(128 + signal.SIGTERM, code)
            self.assertEqual(1, len(prepared))
            self.assertEqual("owner-1", prepared[0][0])
            self.assertIn("owner-1", prepared[0][1])
            self.assertIn("owner-1", prepared[0][2])
            self.assertEqual([True], cleaned)
            summary = json.loads((run_dir / "summary.json").read_text())
            manifest = json.loads((run_dir / "manifest.json").read_text())
            self.assertEqual(signal.SIGTERM, summary["results"][0]["interrupted"])
            self.assertEqual(signal.SIGTERM, manifest["interrupted"])
            self.assertEqual("owner-1", manifest["ownership_id"])
            self.assertTrue(summary["cleanup"]["ok"])

    def test_early_signal_still_writes_an_interrupted_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            run_dir.mkdir()

            def terminate(*_args, **_kwargs):
                raise monitoring_run._SignalTermination(signal.SIGTERM)

            with patch.object(monitoring_run, "local_host", side_effect=terminate):
                code = monitoring_run.execute(self._args(), run_dir, "run-1")

            self.assertEqual(128 + signal.SIGTERM, code)
            summary = json.loads((run_dir / "summary.json").read_text())
            self.assertEqual(signal.SIGTERM, summary["results"][0]["interrupted"])
            self.assertFalse(summary["metrics_verified"])

    def test_timeout_message_names_stage_and_elapsed(self):
        with tempfile.TemporaryDirectory() as directory:
            child = SimpleNamespace(
                name="provider",
                poll=lambda: None,
                log_path=Path(directory) / "provider.log",
            )
            with self.assertRaisesRegex(
                RuntimeError,
                r"timed out after .*s waiting for provider registration",
            ):
                monitoring_run.wait_for_json(
                    Path(directory) / "missing.json",
                    child,
                    0.01,
                    "provider registration",
                )

    def test_parser_protocol_default_comes_from_scenario_module(self):
        args = monitoring_run.parser().parse_args([
            "--polaris-server", "127.0.0.1:8091",
        ])
        self.assertEqual(MCP_PROTOCOL_VERSION, args.protocol_version)

    def test_retain_parser_and_monitoring_cleanup_stops_owned_process(self):
        args = monitoring_run.parser().parse_args([
            "--polaris-server", "127.0.0.1:8091",
            "--retain",
        ])
        self.assertTrue(args.retain)
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
        )
        try:
            owned = psutil.Process(process.pid)
            with tempfile.TemporaryDirectory() as directory:
                run_dir = Path(directory)
                (run_dir / "retained-processes.json").write_text(
                    json.dumps({
                        "processes": [{
                            "name": "provider",
                            "pid": owned.pid,
                            "created": owned.create_time(),
                            "command": owned.cmdline(),
                        }],
                    }),
                    encoding="utf-8",
                )
                monitoring_cleanup._stop_retained_processes(run_dir, True)
                self.assertTrue(process.poll() is None)
                result = monitoring_cleanup._stop_retained_processes(run_dir, False)
                self.assertFalse(process.wait(timeout=5) is None)
                self.assertEqual(
                    [{"name": "provider", "pid": owned.pid}],
                    result["stopped"],
                )
                self.assertEqual(
                    {"stopped": [], "skipped": []},
                    monitoring_cleanup._stop_retained_processes(run_dir, False),
                )
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)

    def test_explicit_run_dir_refuses_stale_verification_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory)
            (run_dir / "push-agent.accepted.json").write_text("{}", encoding="utf-8")
            args = self._args("--run-dir", str(run_dir))

            with self.assertRaisesRegex(SystemExit, "must be empty"):
                monitoring_run._prepare_run_dir(args, "run-1")

    def test_explicit_run_dir_accepts_wrapper_owned_initial_files(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory)
            (run_dir / "manifest.json").write_text("{}", encoding="utf-8")
            (run_dir / "console.log").write_text("", encoding="utf-8")
            args = self._args("--run-dir", str(run_dir))

            self.assertEqual(run_dir.resolve(), monitoring_run._prepare_run_dir(args, "run-1"))


class ScenarioEndpointTests(IsolatedAsyncioTestCase):
    def test_scenario_body_classifiers(self):
        self.assertEqual(
            "forbidden",
            a2a_scenario_from_body(json.dumps({
                "method": "SendMessage",
                "params": {"message": {"parts": [{"text": "forbidden"}]}},
            }).encode()),
        )
        self.assertEqual(
            "unavailable",
            a2a_scenario_from_body(b'{"message":{"parts":[{"text":"unavailable"}]}}'),
        )
        self.assertEqual("slow", a2a_scenario_from_body(b'{"text":"slow"}'))
        self.assertEqual("fast", a2a_scenario_from_body(b'{"text":"fast"}'))
        self.assertEqual(
            "tool-error",
            mcp_scenario_from_body(json.dumps({
                "method": "tools/call",
                "params": {"name": "lookup", "arguments": {"status": "tool-error"}},
            }).encode()),
        )
        self.assertEqual(
            "other",
            mcp_scenario_from_body(json.dumps({
                "method": "tools/list", "params": {},
            }).encode()),
        )

    async def test_asgi_middleware_injects_errors_and_replays_body(self):
        async def downstream(scope, receive, send):
            message = await receive()
            body = message.get("body", b"")
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"echo:" + body})

        app = ScenarioA2AMiddleware(
            downstream, fast_delay=0, slow_delay=0, error_delay=0,
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://monitoring.test",
        ) as client:
            forbidden = await client.post("/", json={"text": "forbidden"})
            self.assertEqual(403, forbidden.status_code)
            unavailable = await client.post("/", json={"text": "unavailable"})
            self.assertEqual(503, unavailable.status_code)
            normal = await client.post("/", json={"text": "fast"})
            self.assertEqual(200, normal.status_code)
            self.assertIn(b"echo:", normal.content)

        mcp_app = ScenarioMCPMiddleware(
            downstream, fast_delay=0, slow_delay=0, error_delay=0,
        )
        transport = httpx.ASGITransport(app=mcp_app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://monitoring.test",
        ) as client:
            rejected = await client.post("/mcp", json={
                "method": "tools/call",
                "params": {"arguments": {"status": "forbidden"}},
            })
            self.assertEqual(403, rejected.status_code)
            listed = await client.post("/mcp", json={"method": "tools/list"})
            self.assertEqual(200, listed.status_code)
            self.assertIn(b"tools/list", listed.content)

    async def test_mcp_tool_error_raises_for_protocol_is_error_mapping(self):
        from mcp.server.mcpserver.exceptions import ToolError

        server = create_scenario_mcp_server("monitored-mcp")
        with self.assertRaises(ToolError):
            await server.call_tool("lookup", {"status": "tool-error"})
        result = await server.call_tool("search", {"status": "fast"})
        self.assertFalse(getattr(result, "is_error", False))

    def test_a2a_app_uses_real_card(self):
        app, card = create_scenario_a2a_app(
            "monitor-agent", "http://127.0.0.1:18080/",
            fast_delay=0, slow_delay=0, error_delay=0,
        )
        self.assertIsNotNone(app)
        self.assertEqual("monitor-agent", card.name)
        self.assertTrue(card.capabilities.streaming)


class CallerConfigurationTests(TestCase):
    def test_pull_configuration_defaults_to_v2_pull(self):
        config = build_caller_configuration(
            polaris_server="127.0.0.1:8091",
            mode="pull",
            metrics_port=28081,
            metrics_interval_ms=500,
        )
        config.verify()
        prometheus = config.get_global().get_stat_reporter().get_prometheus()
        self.assertTrue(config.get_global().get_stat_reporter().is_enable())
        self.assertEqual(["prometheus"], config.get_global().get_stat_reporter().get_chain())
        self.assertEqual("pull", prometheus.type)
        self.assertEqual(2, prometheus.report_version)
        self.assertEqual("/metrics", prometheus.path)
        self.assertEqual(1000, prometheus.interval)
        self.assertEqual(28081, config.get_global().get_admin().port)
        self.assertEqual("127.0.0.1", config.get_global().get_admin().host)

    def test_push_configuration_sets_address(self):
        config = build_caller_configuration(
            polaris_server="127.0.0.1:8091",
            mode="push",
            metrics_port=0,
            metrics_interval_ms=2000,
            pushgateway_address="http://127.0.0.1:39091",
        )
        config.verify()
        prometheus = config.get_global().get_stat_reporter().get_prometheus()
        self.assertEqual("push", prometheus.type)
        self.assertEqual(["http://127.0.0.1:39091"], prometheus.address)
        self.assertEqual(2000, prometheus.interval)
        with self.assertRaises(ValueError):
            build_caller_configuration(
                polaris_server="127.0.0.1:8091",
                mode="push",
                metrics_port=0,
                metrics_interval_ms=1000,
                pushgateway_address="",
            )

    def test_non_streaming_resolver_view_does_not_mutate_original(self):
        class Card:
            def __init__(self):
                self.capabilities = type("Capabilities", (), {"streaming": True})()

        class Resolved:
            def __init__(self):
                self.card = Card()
                self.namespace = "ns"
                self.consumer = object()

            def copy(self):
                copied = Resolved()
                copied.card.capabilities.streaming = self.card.capabilities.streaming
                return copied

        class Inner:
            namespace = "ns"
            consumer = object()

            def __init__(self):
                self.resolved = Resolved()

            async def async_resolve_card(self, *_args, **_kwargs):
                return self.resolved

            def invalidate(self, *args, **kwargs):
                return None

            async def async_close(self):
                return None

        inner = Inner()
        view = NonStreamingResolverView(inner)
        result = asyncio.run(view.async_resolve_card("agent"))
        self.assertFalse(result.card.capabilities.streaming)
        self.assertTrue(inner.resolved.card.capabilities.streaming)


class _FakeUpstreamResponse:
    def __init__(self, status, headers=None, body=b""):
        self.status = status
        self.headers = headers or {}
        self._body = body

    def read(self, *_args):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _FakeUpstream:
    def __init__(self):
        self.requests = []
        self.status = 202
        self.receipt_mode = "mirror"

    def open(self, request, timeout=None):
        self.requests.append({
            "method": request.get_method(),
            "url": request.full_url,
            "headers": dict(request.header_items()),
            "body": request.data,
            "timeout": timeout,
        })
        batch_id = request.get_header("X-polaris-metrics-batch-id", "")
        headers = {}
        if self.receipt_mode == "mirror":
            headers["X-Polaris-Metrics-Accepted-Batch-ID"] = batch_id
        elif self.receipt_mode == "wrong":
            headers["X-Polaris-Metrics-Accepted-Batch-ID"] = "wrong"
        if self.status >= 400:
            raise urllib.error.HTTPError(
                request.full_url, self.status, "upstream error", headers, io.BytesIO(b""),
            )
        return _FakeUpstreamResponse(self.status, headers)


class PushRelayTests(TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.relay = PushRelay(
            "http://127.0.0.1:39091",
            Path(self.tempdir.name),
            token="relay-secret",
            timeout=2.0,
        )
        self.upstream = _FakeUpstream()
        self.relay.opener = self.upstream

    def tearDown(self):
        self.tempdir.cleanup()

    def _request(self, method, path, headers, body):
        status, response_headers, payload = self.relay.handle(
            method, path, headers, body,
        )
        return status, {
            key.lower(): value for key, value in response_headers.items()
        }, payload

    @staticmethod
    def _headers(batch_id, minute=1700000040):
        return {
            "Content-Type": "text/plain; version=0.0.4; charset=utf-8",
            "X-Polaris-Metrics-Version": "2",
            "X-Polaris-Metrics-SDK-Context-ID": "ctx-1",
            "X-Polaris-Metrics-Batch-ID": batch_id,
            "X-Polaris-Metrics-Completed-Minute": str(minute),
        }

    def test_forwards_matches_receipt_and_records_idempotently(self):
        body = b"upstream_rq_total{callee_service=\"agent\"} 1\n"
        path = "/metrics/job/polaris-client/callee_instance_type/agent"
        status, headers, _ = self._request("PUT", path, self._headers("batch-1"), body)
        self.assertEqual(202, status)
        self.assertEqual("batch-1", headers["x-polaris-metrics-accepted-batch-id"])
        self.assertEqual(1, len(self.upstream.requests))
        forwarded = self.upstream.requests[0]
        self.assertEqual(
            "http://127.0.0.1:39091" + path, forwarded["url"],
        )
        self.assertEqual("PUT", forwarded["method"])
        self.assertEqual("2", forwarded["headers"]["X-polaris-metrics-version"])
        self.assertEqual(body, forwarded["body"])
        self.assertEqual(
            "Bearer relay-secret", forwarded["headers"]["Authorization"],
        )

        accepted = json.loads(
            (Path(self.tempdir.name) / "push-agent.accepted.json").read_text()
        )
        self.assertEqual("batch-1", accepted["batch_id"])
        self.assertEqual(202, accepted["gateway_status"])
        self.assertEqual("batch-1", accepted["gateway_receipt"])
        receipts = list((Path(self.tempdir.name) / "push-receipts").glob("*.json"))
        self.assertEqual(1, len(receipts))
        stored = json.loads(receipts[0].read_text())
        self.assertEqual(body.decode(), stored["prometheus_text"])

        duplicate_status, duplicate_headers, _ = self._request(
            "PUT", path, self._headers("batch-1"), body,
        )
        self.assertEqual(202, duplicate_status)
        self.assertEqual("batch-1", duplicate_headers["x-polaris-metrics-accepted-batch-id"])
        self.assertEqual(1, len(self.upstream.requests))

        conflict_status, _, _ = self._request(
            "PUT", path, self._headers("batch-1"), body + b"upstream_rq_success{} 1\n",
        )
        self.assertEqual(409, conflict_status)
        self.assertEqual(1, len(self.upstream.requests))

    def test_accepts_missing_receipt_and_records_batch(self):
        path = "/metrics/job/polaris-client/callee_instance_type/mcp"
        body = b"upstream_rq_total{callee_service=\"mcp\"} 1\n"
        self.upstream.receipt_mode = "missing"
        status, headers, _ = self._request("PUT", path, self._headers("batch-2"), body)
        self.assertEqual(202, status)
        self.assertNotIn("x-polaris-metrics-accepted-batch-id", headers)
        accepted = json.loads(
            (Path(self.tempdir.name) / "push-mcp.accepted.json").read_text()
        )
        self.assertEqual("batch-2", accepted["batch_id"])
        self.assertEqual(202, accepted["gateway_status"])
        self.assertEqual("", accepted["gateway_receipt"])
        self.assertEqual(
            1, len(list((Path(self.tempdir.name) / "push-receipts").glob("*.json")))
        )

    def test_rejects_wrong_receipt_and_accepts_200(self):
        path = "/metrics/job/polaris-client/callee_instance_type/mcp"
        body = b"upstream_rq_total{callee_service=\"mcp\"} 1\n"
        self.upstream.receipt_mode = "wrong"
        status, _, _ = self._request("PUT", path, self._headers("batch-3"), body)
        self.assertEqual(502, status)
        self.assertFalse(
            (Path(self.tempdir.name) / "push-mcp.accepted.json").exists()
        )

        self.upstream.receipt_mode = "mirror"
        self.upstream.status = 200
        status, headers, _ = self._request("PUT", path, self._headers("batch-4"), body)
        self.assertEqual(200, status)
        self.assertEqual("batch-4", headers["x-polaris-metrics-accepted-batch-id"])

    def test_rejects_legacy_v1_groups_and_invalid_requests(self):
        for method in ("POST", "PUT", "DELETE"):
            status, _, body = self._request(
                method,
                "/metrics/job/polaris-client/instance/client-1",
                {},
                b"legacy",
            )
            self.assertEqual(410, status)
            self.assertIn(b"reportVersion 2", body)
        self.assertEqual(0, len(self.upstream.requests))

        path = "/metrics/job/polaris-client/callee_instance_type/agent"
        status, _, _ = self._request("POST", path, self._headers("batch-5"), b"x")
        self.assertEqual(405, status)
        bad_type = "/metrics/job/polaris-client/callee_instance_type/other"
        status, _, _ = self._request("PUT", bad_type, self._headers("batch-6"), b"x")
        self.assertEqual(400, status)
        bad_headers = self._headers("batch-7")
        bad_headers["X-Polaris-Metrics-Version"] = "1"
        status, _, _ = self._request("PUT", path, bad_headers, b"x")
        self.assertEqual(400, status)

    def test_serializes_duplicate_batches_before_forwarding(self):
        original_open = self.upstream.open
        started = threading.Event()
        release = threading.Event()

        def slow_open(request, timeout=None):
            started.set()
            release.wait(2)
            return original_open(request, timeout=timeout)

        self.upstream.open = slow_open
        path = "/metrics/job/polaris-client/callee_instance_type/agent"
        body = b'upstream_rq_total{callee_service="agent"} 1\n'
        results = []

        def send():
            results.append(self._request(
                "PUT", path, self._headers("batch-duplicate"), body,
            ))

        first = threading.Thread(target=send)
        second = threading.Thread(target=send)
        first.start()
        self.assertTrue(started.wait(2))
        second.start()
        time.sleep(0.05)
        release.set()
        first.join(2)
        second.join(2)

        self.assertEqual(1, len(self.upstream.requests))
        self.assertEqual([202, 202], sorted(status for status, _, _ in results))


class PushAcceptanceValidationTests(TestCase):
    def _write_accepted(self, root: Path, receipt=None):
        payload = {
            "callee_instance_type": "agent",
            "gateway_status": 202,
            "sdk_context_id": "ctx-1",
            "batch_id": "batch-1",
        }
        if receipt is not None:
            payload["gateway_receipt"] = receipt
        path = root / "push-agent.accepted.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return payload, path

    def test_accepts_missing_and_matching_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "push-receipts").mkdir()
            accepted, path = self._write_accepted(root)
            self.assertEqual("batch-1", _validate_accepted(path, "agent")["batch_id"])
            record = {
                **accepted,
                "completed_minute": 60,
                "prometheus_text": "upstream_rq_total 1\n",
            }
            (root / "push-receipts" / "one.json").write_text(
                json.dumps(record), encoding="utf-8",
            )
            self.assertEqual(1, len(_load_receipts(root, "agent", accepted)))

            accepted, path = self._write_accepted(root, receipt="batch-1")
            self.assertEqual("batch-1", _validate_accepted(path, "agent")["batch_id"])
            record["gateway_receipt"] = "batch-1"
            (root / "push-receipts" / "one.json").write_text(
                json.dumps(record), encoding="utf-8",
            )
            self.assertEqual(1, len(_load_receipts(root, "agent", accepted)))

    def test_rejects_mismatched_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "push-receipts").mkdir()
            accepted, path = self._write_accepted(root, receipt="other")
            with self.assertRaises(AssertionError):
                _validate_accepted(path, "agent")
            record = {
                **accepted,
                "completed_minute": 60,
                "prometheus_text": "upstream_rq_total 1\n",
            }
            (root / "push-receipts" / "one.json").write_text(
                json.dumps(record), encoding="utf-8",
            )
            with self.assertRaises(AssertionError):
                _load_receipts(root, "agent", accepted)


class CloudWrapperTests(TestCase):
    def _run(self, args, *, env=None, cwd=REPO_ROOT):
        merged = os.environ.copy()
        merged.update(env or {})
        if args and args[0] == "bash" and shutil.which("bash"):
            args = [shutil.which("bash"), *args[1:]]
        return subprocess.run(
            args,
            cwd=cwd,
            env=merged,
            text=True,
            capture_output=True,
            timeout=30,
        )

    @skipUnless(shutil.which("bash"), "bash is required")
    def test_help_contracts_local_default_and_cloud_push_only(self):
        env = {
            "POLARIS_PYTHON": sys.executable,
            "POLARIS_NO_UV_RUN": "1",
        }
        local_help = self._run(
            ["bash", "integration/monitoring/run-local.sh", "--help"], env=env,
        )
        self.assertEqual(0, local_help.returncode, local_help.stderr)
        self.assertIn("--mode", local_help.stdout)
        self.assertIn("default: pull", local_help.stdout)
        self.assertIn("--pushgateway-address", local_help.stdout)

        auto_discovery_help = self._run(
            ["bash", "integration/cloud/run-e2e.sh", "--help"],
        )
        self.assertEqual(
            0, auto_discovery_help.returncode, auto_discovery_help.stderr,
        )
        self.assertIn("--only", auto_discovery_help.stdout)
        self.assertIn("agentscope/a2a-auto-discovery", auto_discovery_help.stdout)
        self.assertIn("agentscope/monitoring", auto_discovery_help.stdout)
        self.assertIn("--pushgateway-address", auto_discovery_help.stdout)
        self.assertIn("--retain", auto_discovery_help.stdout)
        self.assertIn("default: all registered cases", auto_discovery_help.stdout)

        monitoring_help = self._run(
            ["bash", "integration/cloud/run-monitoring-e2e.sh", "--help"],
        )
        self.assertEqual(0, monitoring_help.returncode, monitoring_help.stderr)
        self.assertIn("--pushgateway-address", monitoring_help.stdout)
        self.assertIn("http://<server-host>:9091", monitoring_help.stdout)
        self.assertIn("--retain", monitoring_help.stdout)
        self.assertIn("only support push", monitoring_help.stdout)

        rejected = self._run([
            "bash", "integration/cloud/run-monitoring-e2e.sh",
            "--server", "127.0.0.1:8091",
            "--pushgateway-address", "http://127.0.0.1:9091",
            "--mode", "pull",
        ])
        self.assertNotEqual(0, rejected.returncode)
        self.assertIn("only supports --mode push", rejected.stderr)

        forced_rejected = self._run([
            "bash", "integration/monitoring/run-cloud-push.sh", "--mode", "pull",
        ], env=env)
        self.assertEqual(2, forced_rejected.returncode)
        self.assertIn("always uses --mode push", forced_rejected.stderr)

        for script in (
            "integration/cloud/build-package.sh",
            "integration/cloud/run-e2e.sh",
            "integration/cloud/run-monitoring-e2e.sh",
            "integration/cloud/cleanup.sh",
            "integration/cloud/cleanup-monitoring.sh",
            "integration/cloud/pack-logs.sh",
            "integration/cloud/import-logs.sh",
        ):
            result = self._run(["bash", script, "--help"])
            self.assertEqual(0, result.returncode, result.stderr)

    def test_summarizer_preserves_monitoring_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = {
                "run_id": "run-1",
                "package": "pkg",
                "mode": "push",
                "scenario": "mixed",
                "server": "127.0.0.1:8091",
                "namespace": "ns",
                "started_at": "2026-01-01T00:00:00Z",
                "finished_at": "2026-01-01T00:00:10Z",
                "exit_code": 0,
            }
            summary = {
                "passed": 1,
                "failed": 0,
                "metrics_verified": True,
                "series": 8,
                "samples": 56,
                "results": [{
                    "scenario": "agentscope/monitoring",
                    "status": "passed",
                    "code": 0,
                    "run": "run-1",
                }],
            }
            (root / "manifest.json").write_text(json.dumps(manifest))
            (root / "summary.json").write_text(json.dumps(summary))
            result = self._run([
                sys.executable,
                "integration/cloud/summarize-results.py",
                str(root),
                "--collect",
                "--output",
                str(root / "analysis.txt"),
            ])
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("8 / 56", (root / "analysis.txt").read_text())
            retained = json.loads((root / "summary.json").read_text())
            self.assertEqual(1, retained["passed"])
            self.assertEqual("agentscope/monitoring", retained["results"][0]["scenario"])

    @skipUnless(shutil.which("bash"), "bash is required")
    def test_repo_mode_monitoring_wrapper_uses_cloud_fallbacks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            cloud = root / "integration" / "cloud"
            monitoring = root / "integration" / "monitoring"
            cloud.mkdir(parents=True)
            monitoring.mkdir(parents=True)
            (root / "runtime").mkdir()
            (root / "pyproject.toml").write_text("", encoding="utf-8")
            (root / "manifest.json").write_text(json.dumps({
                "target_python": f"{sys.version_info.major}.{sys.version_info.minor}",
            }), encoding="utf-8")
            shutil.copy2(
                REPO_ROOT / "integration" / "cloud" / "run-monitoring-e2e.sh",
                cloud / "run-monitoring-e2e.sh",
            )
            shutil.copy2(
                REPO_ROOT / "integration" / "cloud" / "lib.sh",
                cloud / "lib.sh",
            )
            fake_push = monitoring / "run-cloud-push.sh"
            fake_push.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "printf '%s\\n' \"$@\" > \"${FAKE_PUSH_ARGS_FILE}\"\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_push.chmod(0o755)
            fake_summarizer = cloud / "summarize-results.py"
            fake_summarizer.write_text(
                "import pathlib, sys\n"
                "pathlib.Path(__file__).with_name('summarizer-called').write_text('1')\n"
                "out = sys.argv[sys.argv.index('--output') + 1]\n"
                "pathlib.Path(out).write_text('analysis\\n')\n",
                encoding="utf-8",
            )
            fake_packer = cloud / "pack-logs.sh"
            fake_packer.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "dir=\"$(cd -- \"$(dirname -- \"$0\")\" && pwd)\"\n"
                "touch \"$dir/packer-called\"\n"
                "output=\"\"\n"
                "while (( $# )); do\n"
                "  case \"$1\" in --output) output=\"$2\"; shift 2 ;; *) shift ;; esac\n"
                "done\n"
                "[[ -z \"$output\" ]] || : > \"$output\"\n",
                encoding="utf-8",
            )
            fake_packer.chmod(0o755)
            env = os.environ.copy()
            args_file = root / "fake-push-args.txt"
            env["FAKE_PUSH_ARGS_FILE"] = str(args_file)
            env["PYTHONPATH"] = os.pathsep.join([
                str(REPO_ROOT / "src"),
                str(REPO_ROOT.parent / "polaris-python-agent-mcp-monitoring" / "src"),
            ])

            result = self._run(
                [
                    "bash", str(cloud / "run-monitoring-e2e.sh"),
                    "--server", "127.0.0.1:8091",
                    "--python", sys.executable,
                    "--runs-root", str(root / "cloud-runs"),
                    "--run-id", "run-fallback",
                    "--retain",
                ],
                env=env,
                cwd=root,
            )

            self.assertEqual(0, result.returncode, result.stderr)
            self.assertTrue((cloud / "summarizer-called").is_file())
            self.assertTrue((cloud / "packer-called").is_file())
            self.assertIn("--retain", args_file.read_text(encoding="utf-8").splitlines())
            manifest = json.loads(
                (root / "cloud-runs" / "run-fallback" / "manifest.json").read_text(
                    encoding="utf-8",
                )
            )
            self.assertTrue(manifest["retain"])


if __name__ == "__main__":
    import unittest

    unittest.main()
