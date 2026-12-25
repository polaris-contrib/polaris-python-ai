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

"""Clean up services explicitly recorded by retained monitoring runs."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from integration.monitoring.resources import (  # noqa: E402
    ConsoleClient,
    cleanup_resources,
    derive_console_address,
    normalize_server_address,
)


def _load_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _runs(root: Path, explicit: Path | None) -> list[Path]:
    if explicit is not None:
        return [explicit.resolve()]
    if not root.is_dir():
        return []
    found = []
    for resources in sorted(root.rglob("resources.json")):
        if resources.parent == root or resources.parent.parent == root:
            found.append(resources.parent)
        elif len(resources.relative_to(root).parts) <= 3:
            found.append(resources.parent)
    return found


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Delete Polaris services created by retained monitoring runs"
    )
    parser.add_argument("--runs-root", type=Path)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    cloud_root = Path(os.getenv("CLOUD_RUNS_DIR", str(REPO_ROOT / "cloud-runs")))
    default_root = cloud_root if cloud_root.is_dir() else REPO_ROOT / "integration" / "monitoring" / ".logs"
    run_dirs = _runs(args.runs_root or default_root, args.run_dir)
    if not run_dirs:
        print("No monitoring runs with resources.json were found.")
        return 0

    overall = True
    for run_dir in run_dirs:
        state = _load_json(run_dir / "resources.json")
        services = [
            f"{state[kind]['namespace']}/{state[kind]['name']}"
            for kind in ("agent", "mcp")
            if isinstance(state.get(kind), dict) and state[kind].get("name")
        ]
        if not services:
            continue
        manifest = _load_json(run_dir / "manifest.json")
        server = manifest.get("server") or os.getenv("POLARIS_SERVER_ADDRESS") or ""
        if not server:
            print(f"{run_dir}: missing Polaris server in manifest.json; skipped", file=sys.stderr)
            overall = False
            continue
        grpc_address, host, _ = normalize_server_address(server)
        console_address = manifest.get("console_address") or derive_console_address(
            host,
            8090,
            os.getenv("POLARIS_CONSOLE_ADDRESS", ""),
        )
        print(f"Run: {run_dir}")
        for service in services:
            print(f"  Service: {service}")
        if args.dry_run:
            continue
        result = cleanup_resources(
            ConsoleClient(console_address),
            state,
            grpc_address=grpc_address,
            timeout=15.0,
        )
        (run_dir / "cleanup-result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        if not result.get("ok"):
            print(f"  Cleanup failed: {result}", file=sys.stderr)
            overall = False
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(main())
