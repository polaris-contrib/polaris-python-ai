#!/usr/bin/env python3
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

"""Collect and summarize one polaris-python-ai cloud E2E run."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def load_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def result_status(result: dict) -> str:
    if result.get("invalid"):
        return "invalid_result"
    if result.get("timed_out"):
        return "timed_out"
    if result.get("interrupted") is not None:
        return "interrupted"
    return "passed" if result.get("code") == 0 else "failed"


def collect_results(root: Path) -> dict:
    logs_root = root / "logs"
    results = []
    if logs_root.is_dir():
        for path in sorted(logs_root.rglob("result.json")):
            relative = path.relative_to(logs_root)
            run_directory = relative.parent
            scenario = run_directory.parent.as_posix()
            if scenario == ".":
                scenario = "unknown"
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                payload = {}
            invalid = not isinstance(payload, dict)
            if invalid:
                payload = {}
            result = {
                "scenario": scenario,
                "run": run_directory.name,
                "path": path.relative_to(root).as_posix(),
                "entry": payload.get("entry", ""),
                "code": payload.get("exit_code"),
                "timed_out": bool(payload.get("timed_out", False)),
                "interrupted": payload.get("interrupted"),
                "invalid": invalid,
            }
            result["status"] = result_status(result)
            results.append(result)
    monitoring_summaries = []
    for directory in ("monitoring", "monitoring-agentscope", "monitoring-langgraph"):
        path = root / directory / "summary.json"
        summary = load_json(path)
        if not summary:
            continue
        monitoring_summaries.append(summary)
        monitoring_results = summary.get("results")
        if isinstance(monitoring_results, list):
            for item in monitoring_results:
                if not isinstance(item, dict):
                    continue
                result = dict(item)
                result["scenario"] = result.get("scenario") or "agentscope/monitoring"
                result["path"] = path.relative_to(root).as_posix()
                result["status"] = result_status(result)
                results.append(result)
    passed = sum(1 for item in results if item["status"] == "passed")
    collected = {
        "passed": passed,
        "failed": len(results) - passed,
        "results": results,
        "missing_results": not results,
    }
    if monitoring_summaries:
        collected["metrics_verified"] = all(row.get("metrics_verified") for row in monitoring_summaries)
        for key in ("series", "samples"):
            collected[key] = sum(int(row.get(key, 0) or 0) for row in monitoring_summaries)
    return collected


def summarize(root: Path) -> tuple[int, str]:
    root = root.resolve()
    manifest = load_json(root / "manifest.json")
    summary = load_json(root / "summary.json")
    if not summary:
        summary = collect_results(root)
    results = summary.get("results")
    if not isinstance(results, list):
        results = []
    passed = int(summary.get("passed", 0) or 0)
    failed = int(summary.get("failed", 0) or 0)
    lines = [
        "# Polaris Python AI Cloud E2E Result",
        "",
        f"- Run directory: {root}",
        f"- Run ID: {manifest.get('run_id', '<unknown>')}",
        f"- Package: {manifest.get('package', '<unknown>')}",
        f"- Server: {manifest.get('server', '<unknown>')}",
        f"- Namespace: {manifest.get('namespace', '<unknown>')}",
        f"- Selected cases: {manifest.get('only') or '<all>'}",
        f"- Started: {manifest.get('started_at', '<unknown>')}",
        f"- Finished: {manifest.get('finished_at', '<unknown>')}",
        f"- Runner exit code: {manifest.get('exit_code', '<unknown>')}",
    ]
    if "metrics_verified" in summary:
        lines.append(f"- Metrics verified: {summary.get('metrics_verified')}")
    if "series" in summary or "samples" in summary:
        lines.append(
            f"- Series / samples: {summary.get('series', 0)} / "
            f"{summary.get('samples', 0)}"
        )
    lines.extend(["", f"Result: {passed} passed, {failed} failed"])
    if summary.get("error"):
        lines.extend(["", f"Error: {summary['error']}"])
    if not results:
        lines.extend([
            "",
            "No case result.json was found. Inspect run.log and the logs/ directory.",
        ])
        return 1, "\n".join(lines) + "\n"

    lines.extend([
        "",
        "| Scenario | Status | Code | Run |",
        "| --- | --- | ---: | --- |",
    ])
    for item in results:
        if not isinstance(item, dict):
            continue
        code = item.get("code")
        lines.append(
            f"| {item.get('scenario', '<unknown>')} | "
            f"{item.get('status', '<unknown>')} | "
            f"{'<unknown>' if code is None else code} | "
            f"{item.get('run', '<unknown>')} |"
        )
    failures = [
        str(item.get("scenario"))
        for item in results
        if isinstance(item, dict) and item.get("status") != "passed"
    ]
    if failures:
        lines.extend(["", f"Failed scenarios: {', '.join(failures)}"])
    lines.extend([
        "",
        "Inspect order: summary.json -> case result.json -> verification.log -> "
        "console.log -> polaris/log/ai/a2a -> polaris/backup/ "
        "(monitoring runs: run.log -> push-receipts or pull.metrics).",
    ])
    runner_failed = manifest.get("exit_code") not in (None, 0)
    return (1 if failed or runner_failed else 0), "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument(
        "--output",
        type=Path,
        help="write the analysis to this file (default: RUN/analysis.txt)",
    )
    parser.add_argument(
        "--collect",
        action="store_true",
        help="refresh RUN/summary.json from the copied case result.json files",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="return non-zero when the runner or any case failed",
    )
    args = parser.parse_args()
    root = args.run_directory.resolve()
    if args.collect:
        existing = load_json(root / "summary.json")
        collected = collect_results(root)
        if collected["results"] or not existing.get("results"):
            (root / "summary.json").write_text(
                json.dumps(collected, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
    result, text = summarize(root)
    output = args.output or root / "analysis.txt"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")
    print(text, end="")
    return result if args.strict else 0


if __name__ == "__main__":
    raise SystemExit(main())
