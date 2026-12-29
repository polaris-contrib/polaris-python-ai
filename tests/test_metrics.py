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

from unittest import IsolatedAsyncioTestCase

import pytest
from polaris.pkg.model.service import InstanceType, RetStatus

from polaris_ai.metrics import PolarisAIMetrics, PolarisCallReporter


def test_metrics_bound_label_cardinality_with_overflow_series():
    metrics = PolarisAIMetrics(max_series=2)
    metrics.inc("a2a_discovery_total", service="first")
    metrics.inc("a2a_discovery_total", service="second")
    metrics.inc("a2a_discovery_total", service="third")
    metrics.inc("a2a_discovery_total", service="fourth")
    metrics.inc("mcp_replica_switch_total", service="fifth")

    assert metrics.snapshot() == {
        ("a2a_discovery_total", (("service", "first"),)): 1,
        ("a2a_discovery_total", (("service", "second"),)): 1,
        ("a2a_discovery_total", (("__overflow__", "true"),)): 2,
        ("mcp_replica_switch_total", (("__overflow__", "true"),)): 1,
    }
    with pytest.raises(ValueError, match="max_series"):
        PolarisAIMetrics(max_series=0)


class FakeConsumer:
    def __init__(self):
        self.results = []
        self.sync_results = []

    async def async_update_service_call_result(self, result):
        self.results.append(result)

    def sync_update_service_call_result(self, result):
        self.sync_results.append(result)


class MetricsTests(IsolatedAsyncioTestCase):
    async def test_report_maps_ai_identity_and_failure_status(self):
        consumer = FakeConsumer()
        reporter = PolarisCallReporter(
            consumer,
            "production",
            caller_service="caller",
            labels="env=prod",
        )
        await reporter.report(
            service="agent",
            host="10.0.0.1",
            port=8080,
            method="message/send",
            instance_type=InstanceType.A2A,
            started_at=0,
            success=False,
            timeout=True,
            ret_code=504,
            tool_name="",
            http_status=504,
            completed_at=1700000000.0,
            delay_ns=2_500_000,
        )
        reporter.close()
        result = consumer.sync_results[0]
        self.assertEqual(RetStatus.RetTimeout, result.get_ret_status())
        self.assertEqual("message/send", result.get_method())
        self.assertEqual(InstanceType.A2A, result.instance_type)
        self.assertEqual("production", result.get_namespace())
        self.assertEqual("agent", result.get_service())
        self.assertEqual("10.0.0.1", result.get_host())
        self.assertEqual("caller", result.caller_service.get_service())
        self.assertEqual("env=prod", result.labels)
        self.assertEqual(504, result.get_http_status())
        self.assertEqual(1700000000.0, result.get_completed_at())
        self.assertEqual(2_500_000, result.get_delay_ns())

    async def test_report_sync_maps_framework_call_without_using_event_loop(self):
        consumer = FakeConsumer()
        reporter = PolarisCallReporter(consumer, "production")
        reporter.report_sync(
            service="graph-service",
            host="10.0.0.8",
            port=8123,
            method="langgraph.invoke",
            instance_type=InstanceType.LANGGRAPH,
            started_at=0,
            success=True,
        )
        reporter.close()
        result = consumer.sync_results[0]
        self.assertEqual(RetStatus.RetSuccess, result.get_ret_status())
        self.assertEqual("langgraph.invoke", result.get_method())
        self.assertEqual(InstanceType.LANGGRAPH, result.instance_type)
        self.assertEqual("production", result.get_namespace())
        self.assertEqual("graph-service", result.get_service())
        self.assertEqual(0, result.get_http_status())
        self.assertEqual("", result.get_tool_name())
