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

"""Prometheus exposition parsing and exact v2 monitoring assertions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from prometheus_client.parser import text_string_to_metric_families

from polaris_ai.monitoring import require_v2_monitoring_support

V2_METRICS, V2_PULL_LABELS, V2_PUSH_LABELS = require_v2_monitoring_support()

EPSILON_MS = 0.000001


@dataclass(frozen=True)
class ExpectedSeries:
    """One expected aggregated v2 call series."""

    service: str
    instance_type: str
    method: str
    tool: str
    result: str
    code: int
    total: int
    success: int
    status_4xx: int
    status_5xx: int
    duration_mode: str


def expected_series(
    scenario: str,
    agent_service: str,
    mcp_service: str,
    *,
    instance_type: str = "",
    remote_service: str = "",
) -> list[ExpectedSeries]:
    """Return the exact series expected for one deterministic scenario."""
    if scenario not in ("success", "mixed"):
        raise ValueError(f"unsupported scenario: {scenario}")
    if scenario == "success":
        agent = [
            ExpectedSeries(
                agent_service, "agent", "SendMessage", "", "success", 0,
                1, 1, 0, 0, "single",
            ),
            ExpectedSeries(
                agent_service, "agent", "SendStreamingMessage", "", "success", 0,
                1, 1, 0, 0, "single",
            ),
        ]
        mcp = [
            ExpectedSeries(
                mcp_service, "mcp", "tools/call", "search", "success", 0,
                1, 1, 0, 0, "single",
            ),
            ExpectedSeries(
                mcp_service, "mcp", "tools/call", "lookup", "success", 0,
                1, 1, 0, 0, "single",
            ),
        ]
    else:
        agent = [
            ExpectedSeries(
                agent_service, "agent", "SendMessage", "", "success", 0,
                2, 2, 0, 0, "multi",
            ),
            ExpectedSeries(
                agent_service, "agent", "SendMessage", "", "fail", 403,
                1, 0, 1, 0, "single",
            ),
            ExpectedSeries(
                agent_service, "agent", "SendMessage", "", "fail", 503,
                1, 0, 0, 1, "single",
            ),
            ExpectedSeries(
                agent_service, "agent", "SendStreamingMessage", "", "success", 0,
                1, 1, 0, 0, "single",
            ),
        ]
        mcp = [
            ExpectedSeries(
                mcp_service, "mcp", "tools/call", "search", "success", 0,
                2, 2, 0, 0, "multi",
            ),
            ExpectedSeries(
                mcp_service, "mcp", "tools/call", "search", "fail", 403,
                1, 0, 1, 0, "single",
            ),
            ExpectedSeries(
                mcp_service, "mcp", "tools/call", "search", "fail", 503,
                1, 0, 0, 1, "single",
            ),
            ExpectedSeries(
                mcp_service, "mcp", "tools/call", "lookup", "fail", -1,
                1, 0, 0, 0, "single",
            ),
        ]
    if remote_service:
        agent.extend(
            ExpectedSeries(remote_service, "agent", method, "", "success", 0, 1, 1, 0, 0, "single")
            for method in ("langgraph.invoke", "langgraph.stream")
        )
    result = agent + mcp
    if instance_type:
        if instance_type not in ("agent", "mcp"):
            raise ValueError(f"unsupported instance type: {instance_type}")
        result = [item for item in result if item.instance_type == instance_type]
    return result


def parse_prometheus_samples(text: str) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    """Parse v2 samples from Prometheus text exposition."""
    samples: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            if sample.name not in V2_METRICS:
                continue
            key = (sample.name, tuple(sorted(sample.labels.items())))
            if key in samples:
                raise AssertionError(f"duplicate Prometheus sample: {sample.name} {sample.labels}")
            samples[key] = float(sample.value)
    return samples


def _series_key(labels: dict[str, str], *, push: bool):
    return (
        labels.get("callee_namespace", ""),
        labels.get("callee_service", ""),
        labels.get("callee_instance_type", "") if not push else "",
        labels.get("callee_method", ""),
        labels.get("callee_tool", ""),
        labels.get("callee_result", ""),
        labels.get("callee_result_code", ""),
        labels.get("callee_instance", ""),
        labels.get("caller_namespace", ""),
        labels.get("caller_service", ""),
        labels.get("caller_ip", ""),
        labels.get("caller_labels", ""),
    )


def _collect_series(text: str, *, push: bool):
    samples = parse_prometheus_samples(text)
    series: dict[tuple, dict[str, float]] = {}
    labels_by_series: dict[tuple, dict[str, str]] = {}
    for (metric, label_items), value in samples.items():
        labels = dict(label_items)
        key = _series_key(labels, push=push)
        series.setdefault(key, {})[metric] = value
        labels_by_series.setdefault(key, labels)
    return series, labels_by_series


def _escape_label(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace('"', '\\"')
    )


def _format_labels(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    return "{" + ",".join(
        f'{key}="{_escape_label(value)}"' for key, value in sorted(labels.items())
    ) + "}"


def _merge_snapshots(snapshots: Iterable[str], *, push: bool) -> str:
    merged: dict[tuple, dict[str, float]] = {}
    merged_labels: dict[tuple, dict[str, str]] = {}
    for snapshot in snapshots:
        series, labels = _collect_series(snapshot, push=push)
        for key, values in series.items():
            target = merged.setdefault(key, {})
            for metric, value in values.items():
                if metric == "upstream_rq_max_timeout":
                    target[metric] = max(target.get(metric, value), value)
                elif metric == "upstream_rq_min_timeout":
                    target[metric] = min(target.get(metric, value), value)
                else:
                    target[metric] = target.get(metric, 0.0) + value
            merged_labels[key] = labels[key]
    lines = []
    for key in sorted(merged):
        values = merged[key]
        base_labels = dict(merged_labels[key])
        base_labels.pop("metric_name", None)
        for metric in V2_METRICS:
            if metric not in values:
                continue
            labels = dict(base_labels)
            if not push:
                labels["metric_name"] = metric
            lines.append(
                f"{metric}{_format_labels(labels)} {format(values[metric], '.17g')}"
            )
    return "\n".join(lines) + ("\n" if lines else "")


def merge_pull_windows(snapshots: Iterable[str]) -> str:
    """Merge sealed Pull windows as total sums and max/min duration aggregates."""
    return _merge_snapshots(snapshots, push=False)


def merge_push_batches(snapshots: Iterable[str]) -> str:
    """Merge accepted Push batches as total sums and max/min duration aggregates."""
    return _merge_snapshots(snapshots, push=True)


def _assert_close(actual: float, expected: float, description: str):
    if abs(actual - expected) > EPSILON_MS:
        raise AssertionError(
            f"{description}: got {actual}, expected {expected}"
        )


def _verify_series_samples(
    expected: ExpectedSeries,
    values: dict[str, float],
    labels: dict[str, str],
    *,
    namespace: str,
    push: bool,
):
    expected_labels = V2_PUSH_LABELS if push else V2_PULL_LABELS
    missing = [name for name in expected_labels if name not in labels]
    if missing:
        raise AssertionError(
            f"series {expected.service}/{expected.method}/{expected.tool} "
            f"missing labels: {', '.join(missing)}"
        )
    if push:
        forbidden = [name for name in ("callee_instance_type", "metric_name") if name in labels]
        if forbidden:
            raise AssertionError(
                f"push series unexpectedly contains labels: {', '.join(forbidden)}"
            )
    if labels["callee_namespace"] != namespace:
        raise AssertionError(
            f"callee_namespace for {expected.service}: got {labels['callee_namespace']!r}, "
            f"expected {namespace!r}"
        )
    if not labels["callee_instance"]:
        raise AssertionError(f"empty callee_instance for {expected.service}")
    if expected.instance_type == "agent" and labels["callee_tool"] != "":
        raise AssertionError(
            f"agent callee_tool must be empty, got {labels['callee_tool']!r}"
        )
    if not push and labels["callee_instance_type"] != expected.instance_type:
        raise AssertionError(
            f"callee_instance_type for {expected.service}: got "
            f"{labels['callee_instance_type']!r}, expected {expected.instance_type!r}"
        )
    missing_metrics = [name for name in V2_METRICS if name not in values]
    if missing_metrics:
        raise AssertionError(
            f"series {expected.service}/{expected.method}/{expected.tool} "
            f"missing metrics: {', '.join(missing_metrics)}"
        )
    _assert_close(
        values["upstream_rq_total"], expected.total,
        f"upstream_rq_total for {expected.service}/{expected.method}/{expected.tool}",
    )
    _assert_close(
        values["upstream_rq_success"], expected.success,
        f"upstream_rq_success for {expected.service}/{expected.method}/{expected.tool}",
    )
    _assert_close(
        values["upstream_rq_4xx"], expected.status_4xx,
        f"upstream_rq_4xx for {expected.service}/{expected.method}/{expected.tool}",
    )
    _assert_close(
        values["upstream_rq_5xx"], expected.status_5xx,
        f"upstream_rq_5xx for {expected.service}/{expected.method}/{expected.tool}",
    )
    total_delay = values["upstream_rq_timeout"]
    max_delay = values["upstream_rq_max_timeout"]
    min_delay = values["upstream_rq_min_timeout"]
    if min_delay <= 0 or max_delay <= 0 or total_delay <= 0:
        raise AssertionError(
            f"durations must be positive for {expected.service}/{expected.method}/"
            f"{expected.tool}: sum={total_delay} max={max_delay} min={min_delay}"
        )
    if expected.duration_mode == "single":
        _assert_close(total_delay, max_delay, "single-call delay sum vs max")
        _assert_close(max_delay, min_delay, "single-call delay max vs min")
    else:
        if max_delay - min_delay <= EPSILON_MS:
            raise AssertionError(
                f"multi-call max must exceed min: max={max_delay} min={min_delay}"
            )
        if total_delay - max_delay <= EPSILON_MS:
            raise AssertionError(
                f"multi-call sum must exceed max: sum={total_delay} max={max_delay}"
            )
        if total_delay + EPSILON_MS < max_delay + min_delay:
            raise AssertionError(
                f"multi-call sum {total_delay} is smaller than max+min "
                f"{max_delay + min_delay}"
            )


def verify_metrics(
    text: str,
    *,
    scenario: str,
    namespace: str,
    agent_service: str,
    mcp_service: str,
    push: bool = False,
    instance_type: str = "",
    remote_service: str = "",
) -> int:
    """Assert the exact v2 series/samples; return the number of verified series.

    This verifier models the deterministic single-caller monitoring scenario.
    Series from multiple caller identities are rejected explicitly rather than
    being merged or misreported as duplicate callee series.
    """
    expected = expected_series(
        scenario,
        agent_service,
        mcp_service,
        instance_type=instance_type,
        remote_service=remote_service,
    )
    series, labels_by_series = _collect_series(text, push=push)
    if not push:
        series = {
            key: values for key, values in series.items()
            if labels_by_series[key].get("callee_instance_type") in ("agent", "mcp")
        }
        labels_by_series = {
            key: labels_by_series[key] for key in series
        }
    caller_dimensions = {
        (
            labels.get("caller_namespace", ""),
            labels.get("caller_service", ""),
            labels.get("caller_ip", ""),
            labels.get("caller_labels", ""),
        )
        for labels in labels_by_series.values()
    }
    if len(caller_dimensions) > 1:
        raise AssertionError(
            "verify_metrics supports a single caller; found caller dimensions: "
            f"{sorted(caller_dimensions)}"
        )
    total_series = sum(1 for values in series.values() if "upstream_rq_total" in values)
    total_samples = sum(len(values) for values in series.values())
    if total_series != len(expected):
        raise AssertionError(
            f"metrics contain {total_series} call series, want {len(expected)}"
        )
    if total_samples != len(expected) * len(V2_METRICS):
        raise AssertionError(
            f"metrics contain {total_samples} call samples, want "
            f"{len(expected) * len(V2_METRICS)}"
        )
    index = {}
    for key, values in series.items():
        labels = labels_by_series[key]
        required_labels = V2_PUSH_LABELS if push else V2_PULL_LABELS
        missing = [name for name in required_labels if name not in labels]
        if missing:
            raise AssertionError(
                f"metric series missing labels: {', '.join(missing)}"
            )
        if push:
            logical_type = instance_type
        else:
            logical_type = labels["callee_instance_type"]
        lookup = (
            logical_type,
            labels["callee_service"],
            labels["callee_method"],
            labels["callee_tool"],
            labels["callee_result"],
            labels["callee_result_code"],
        )
        if lookup in index:
            raise AssertionError(f"duplicate logical metric series: {lookup}")
        index[lookup] = (values, labels)
    for item in expected:
        lookup = (
            item.instance_type,
            item.service,
            item.method,
            item.tool,
            item.result,
            str(item.code),
        )
        if lookup not in index:
            raise AssertionError(f"missing metric series: {lookup}")
        values, labels = index[lookup]
        _verify_series_samples(
            item,
            values,
            labels,
            namespace=namespace,
            push=push,
        )
    return len(expected)
