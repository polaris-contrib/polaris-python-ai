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

"""Run local Pull/Push and cloud Push monitoring verification."""

from __future__ import annotations

import argparse
import json
import os
import platform
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import psutil

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from examples.agentscope.monitoring.scenario import MCP_PROTOCOL_VERSION  # noqa: E402
from integration.monitoring.assertions import (  # noqa: E402
    V2_METRICS,
    merge_pull_windows,
    merge_push_batches,
    verify_metrics,
)
from integration.monitoring.resources import (  # noqa: E402
    ConsoleClient,
    cleanup_resources,
    default_service_name,
    derive_console_address,
    generate_run_id,
    local_host,
    normalize_server_address,
    prepare_resources,
)

LOG_BASE = REPO_ROOT / "integration" / "monitoring" / ".logs"


class _SignalTermination(BaseException):
    """Turn one termination signal into a cleanup-aware exception."""

    def __init__(self, signum: int):
        self.signum = int(signum)
        super().__init__(f"received signal {self.signum}")


def _install_termination_handlers() -> dict[int, object]:
    """Install signal handlers when the runner owns the main thread."""
    if threading.current_thread() is not threading.main_thread():
        return {}
    previous = {}

    def terminate(signum, _frame):
        raise _SignalTermination(signum)

    for signum in (signal.SIGTERM, signal.SIGINT):
        previous[signum] = signal.getsignal(signum)
        signal.signal(signum, terminate)
    return previous


def _ignore_termination_signals():
    """Keep cleanup and summary writing atomic after the first signal."""
    if threading.current_thread() is not threading.main_thread():
        return
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, signal.SIG_IGN)


def _restore_termination_handlers(previous: dict[int, object]):
    if threading.current_thread() is not threading.main_thread():
        return
    for signum, handler in previous.items():
        signal.signal(signum, handler)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Tee:
    def __init__(self, stream, logfile):
        self.stream = stream
        self.logfile = logfile

    def write(self, value):
        self.logfile.write(value)
        self.logfile.flush()
        return self.stream.write(value)

    def flush(self):
        self.logfile.flush()
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


@contextmanager
def capture_run_log(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    original_stdout, original_stderr = sys.stdout, sys.stderr
    with path.open("a", encoding="utf-8") as stream:
        sys.stdout = _Tee(original_stdout, stream)
        sys.stderr = _Tee(original_stderr, stream)
        try:
            yield
        finally:
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            finally:
                sys.stdout, sys.stderr = original_stdout, original_stderr


def write_json(path: Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def read_json(path: Path, default=None):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default
    return value if isinstance(value, dict) else default


def tail(path: Path, lines: int = 80) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:])


@dataclass
class ChildProcess:
    name: str
    process: subprocess.Popen
    stream: object
    log_path: Path

    def poll(self):
        return self.process.poll()

    def wait(self, timeout: float | None = None) -> int:
        code = self.process.wait(timeout=timeout)
        self.stream.close()
        return code

    def terminate(self, timeout: float = 10.0):
        try:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    try:
                        self.process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
        finally:
            try:
                self.stream.close()
            except Exception:
                pass


def start_child(
    name: str,
    command: list[str],
    log_path: Path,
    *,
    new_session: bool = False,
) -> ChildProcess:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + existing if existing else "")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stream = log_path.open("wb")
    options = {}
    if new_session:
        options = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            if os.name == "nt"
            else {"start_new_session": True}
        )
    process = subprocess.Popen(
        command,
        cwd=str(REPO_ROOT),
        env=env,
        stdout=stream,
        stderr=subprocess.STDOUT,
        **options,
    )
    return ChildProcess(name, process, stream, log_path)


def wait_for_json(path: Path, child: ChildProcess, timeout: float, description: str):
    started = time.monotonic()
    deadline = started + timeout
    while time.monotonic() < deadline:
        if path.is_file():
            value = read_json(path)
            if value is not None:
                return value
        code = child.poll()
        if code is not None:
            if path.is_file():
                value = read_json(path)
                if value is not None:
                    return value
            raise RuntimeError(
                f"{child.name} exited with code {code} before {description}; "
                f"log tail:\n{tail(child.log_path)}"
            )
        time.sleep(0.1)
    raise RuntimeError(
        f"timed out after {time.monotonic() - started:.1f}s waiting for {description}; "
        f"log tail:\n{tail(child.log_path)}"
    )


def wait_for_text(path: Path, child: ChildProcess, timeout: float, description: str) -> str:
    started = time.monotonic()
    deadline = started + timeout
    while time.monotonic() < deadline:
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value
        code = child.poll()
        if code is not None:
            raise RuntimeError(
                f"{child.name} exited with code {code} before {description}; "
                f"log tail:\n{tail(child.log_path)}"
            )
        time.sleep(0.1)
    raise RuntimeError(
        f"timed out after {time.monotonic() - started:.1f}s waiting for {description}; "
        f"log tail:\n{tail(child.log_path)}"
    )


def _http_get(url: str, timeout: float = 3.0):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, method="GET")
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def verify_pull(
    run_dir: Path,
    caller: ChildProcess,
    ready: dict,
    args,
    *,
    agent_service: str,
    mcp_service: str,
) -> dict:
    port = ready.get("metrics_port") or args.metrics_port
    if not port:
        raise RuntimeError("Pull mode caller did not report a metrics port")
    url = f"http://127.0.0.1:{int(port)}/metrics"
    windows_dir = run_dir / "pull.windows"
    windows_dir.mkdir(parents=True, exist_ok=True)
    window_ids_path = run_dir / "pull.window-ids"
    window_ids_path.write_text("", encoding="utf-8")
    seen_windows = set()
    snapshots = []
    last_error = ""
    started = time.monotonic()
    deadline = started + args.verify_timeout
    while time.monotonic() < deadline:
        if caller.poll() is not None:
            raise RuntimeError(
                f"Pull caller exited before metrics verification; log tail:\n"
                f"{tail(caller.log_path)}"
            )
        try:
            status, headers, body = _http_get(url)
        except Exception as error:
            last_error = f"GET {url} failed: {error}"
            time.sleep(0.1)
            continue
        if status != 200:
            last_error = f"GET {url} returned HTTP {status}"
            time.sleep(0.1)
            continue
        window_id = (headers.get("X-Polaris-Metrics-Window-ID") or "").strip()
        if not window_id:
            raise RuntimeError(
                "pull metrics response has no X-Polaris-Metrics-Window-ID header"
            )
        snapshot_text = body.decode("utf-8", errors="replace")
        (run_dir / "pull.headers").write_text(
            "".join(f"{key}: {value}\n" for key, value in headers.items()),
            encoding="utf-8",
        )
        (run_dir / "pull.snapshot").write_text(snapshot_text, encoding="utf-8")
        normalized = "\n".join(
            line for line in snapshot_text.splitlines()
            if line.startswith("upstream_rq_")
        )
        if normalized:
            normalized += "\n"
        (run_dir / "pull.v2.snapshot").write_text(normalized, encoding="utf-8")
        if window_id not in seen_windows:
            seen_windows.add(window_id)
            with window_ids_path.open("a", encoding="utf-8") as stream:
                stream.write(window_id + "\n")
            if normalized:
                window_path = windows_dir / f"window-{len(seen_windows)}.metrics"
                window_path.write_text(normalized, encoding="utf-8")
                snapshots.append(normalized)
                merged = merge_pull_windows(snapshots)
                (run_dir / "pull.metrics").write_text(merged, encoding="utf-8")
                try:
                    series = verify_metrics(
                        merged,
                        scenario=args.scenario,
                        namespace=args.namespace,
                        agent_service=agent_service,
                        mcp_service=mcp_service,
                        remote_service=getattr(args, "remote_service", ""),
                    )
                except AssertionError as error:
                    last_error = str(error)
                    (run_dir / "pull.verify.log").write_text(
                        last_error + "\n", encoding="utf-8",
                    )
                else:
                    message = (
                        f"verified {series} series / {series * len(V2_METRICS)} samples "
                        f"across {len(snapshots)} pull window(s): {url}"
                    )
                    (run_dir / "pull.verify.log").write_text(
                        message + "\n", encoding="utf-8",
                    )
                    print(message, flush=True)
                    return {
                        "series": series,
                        "samples": series * len(V2_METRICS),
                        "windows": len(snapshots),
                    }
        time.sleep(0.1)
    raise RuntimeError(
        f"timed out after {time.monotonic() - started:.1f}s verifying pull metrics "
        f"at {url}: {last_error}\n"
        f"{tail(run_dir / 'pull.metrics')}"
    )


def _validate_accepted(path: Path, expected_type: str) -> dict:
    data = read_json(path)
    if data is None:
        raise AssertionError(f"invalid or missing accepted receipt: {path}")
    if data.get("callee_instance_type") != expected_type:
        raise AssertionError(
            f"{path.name} instance type is {data.get('callee_instance_type')!r}, "
            f"expected {expected_type!r}"
        )
    if data.get("gateway_status") not in (200, 202):
        raise AssertionError(
            f"{path.name} gateway status is {data.get('gateway_status')!r}"
        )
    if not data.get("sdk_context_id") or not data.get("batch_id"):
        raise AssertionError(f"{path.name} lacks SDK context or batch ID")
    receipt = data.get("gateway_receipt") or ""
    if receipt and receipt != data.get("batch_id"):
        raise AssertionError(
            f"{path.name} gateway receipt does not match batch ID"
        )
    return data


def _load_receipts(run_dir: Path, expected_type: str, accepted: dict) -> list[dict]:
    receipts = []
    seen = set()
    for path in sorted((run_dir / "push-receipts").glob("*.json")):
        data = read_json(path)
        if data is None or data.get("callee_instance_type") != expected_type:
            continue
        if data.get("gateway_status") not in (200, 202):
            raise AssertionError(
                f"{path.name} gateway status is {data.get('gateway_status')!r}"
            )
        receipt = data.get("gateway_receipt") or ""
        if receipt and receipt != data.get("batch_id"):
            raise AssertionError(f"{path.name} gateway receipt mismatch")
        minute = data.get("completed_minute")
        if not isinstance(minute, int) or minute <= 0 or minute % 60 != 0:
            raise AssertionError(f"{path.name} has invalid completed minute {minute!r}")
        if not data.get("prometheus_text"):
            raise AssertionError(f"{path.name} has empty metrics body")
        key = (data.get("sdk_context_id"), data.get("batch_id"))
        if key not in seen:
            seen.add(key)
            receipts.append(data)
    if not receipts:
        raise AssertionError(
            f"no persisted receipt found for {expected_type} accepted batch"
        )
    accepted_key = (accepted.get("sdk_context_id"), accepted.get("batch_id"))
    if accepted_key not in seen:
        raise AssertionError(
            f"accepted {expected_type} batch is missing from persisted receipts"
        )
    return receipts


def verify_push(
    run_dir: Path,
    caller: ChildProcess,
    args,
    *,
    agent_service: str,
    mcp_service: str,
) -> dict:
    agent_path = run_dir / "push-agent.accepted.json"
    mcp_path = run_dir / "push-mcp.accepted.json"
    started = time.monotonic()
    deadline = started + args.verify_timeout
    last_error = ""
    while time.monotonic() < deadline:
        code = caller.poll()
        if code not in (None, 0):
            raise RuntimeError(
                f"Push caller exited with code {code}; log tail:\n"
                f"{tail(caller.log_path)}"
            )
        if agent_path.is_file() and mcp_path.is_file():
            try:
                accepted_agent = _validate_accepted(agent_path, "agent")
                accepted_mcp = _validate_accepted(mcp_path, "mcp")
                agent_receipts = _load_receipts(run_dir, "agent", accepted_agent)
                mcp_receipts = _load_receipts(run_dir, "mcp", accepted_mcp)
                agent_text = merge_push_batches(
                    item["prometheus_text"] for item in agent_receipts
                )
                mcp_text = merge_push_batches(
                    item["prometheus_text"] for item in mcp_receipts
                )
                (run_dir / "push.agent.metrics").write_text(agent_text, encoding="utf-8")
                (run_dir / "push.mcp.metrics").write_text(mcp_text, encoding="utf-8")
                agent_series = verify_metrics(
                    agent_text,
                    scenario=args.scenario,
                    namespace=args.namespace,
                    agent_service=agent_service,
                    mcp_service=mcp_service,
                    push=True,
                    remote_service=getattr(args, "remote_service", ""),
                    instance_type="agent",
                )
                mcp_series = verify_metrics(
                    mcp_text,
                    scenario=args.scenario,
                    namespace=args.namespace,
                    agent_service=agent_service,
                    mcp_service=mcp_service,
                    push=True,
                    remote_service=getattr(args, "remote_service", ""),
                    instance_type="mcp",
                )
                total_series = agent_series + mcp_series
                message = (
                    f"Pushgateway accepted {len(agent_receipts)} agent and "
                    f"{len(mcp_receipts)} mcp batch(es); verified {total_series} "
                    f"series / {total_series * len(V2_METRICS)} samples"
                )
                (run_dir / "push.acceptance.log").write_text(
                    message + "\n", encoding="utf-8",
                )
                print(message, flush=True)
                return {
                    "series": total_series,
                    "samples": total_series * len(V2_METRICS),
                    "agent_batches": len(agent_receipts),
                    "mcp_batches": len(mcp_receipts),
                }
            except AssertionError as error:
                last_error = str(error)
                (run_dir / "push.acceptance.log").write_text(
                    last_error + "\n", encoding="utf-8",
                )
        if code == 0 and agent_path.is_file() and mcp_path.is_file():
            raise RuntimeError(
                f"Push verification failed after caller completed its flush: "
                f"{last_error}\nrelay log tail:\n{tail(run_dir / 'push-relay.log')}"
            )
        time.sleep(0.2)
    raise RuntimeError(
        f"timed out after {time.monotonic() - started:.1f}s waiting for Pushgateway "
        f"to accept both Agent and MCP batches: "
        f"{last_error}\nrelay log tail:\n{tail(run_dir / 'push-relay.log')}"
    )


def _environment_text(
    args,
    *,
    run_id: str,
    ownership_id: str,
    grpc_address: str,
    console_address: str,
) -> str:
    lines = [
        f"date={utc_now()}",
        f"hostname={socket.gethostname()}",
        f"uname={platform.platform()}",
        f"python={sys.version.split()[0]}",
        f"run_id={run_id}",
        f"ownership_id={ownership_id}",
        f"server={args.polaris_server}",
        f"grpc_address={grpc_address}",
        f"console_address={console_address}",
        f"namespace={args.namespace}",
        f"framework={getattr(args, 'framework', 'agentscope')}",
        f"mode={args.mode}",
        f"scenario={args.scenario}",
        f"verify_timeout={args.verify_timeout}",
        f"metrics_port={args.metrics_port}",
        f"metrics_interval_ms={args.metrics_interval_ms}",
        f"POLARIS_TOKEN_set={str(bool(os.getenv('POLARIS_TOKEN'))).lower()}",
        f"POLARIS_SERVICE_TOKEN_set={str(bool(os.getenv('POLARIS_SERVICE_TOKEN'))).lower()}",
        f"POLARIS_E2E_SERVICE_TOKEN_set="
        f"{str(bool(os.getenv('POLARIS_E2E_SERVICE_TOKEN'))).lower()}",
        f"POLARIS_CONSOLE_TOKEN_set={str(bool(os.getenv('POLARIS_CONSOLE_TOKEN'))).lower()}",
        f"PUSHGATEWAY_TOKEN_set={str(bool(os.getenv('PUSHGATEWAY_TOKEN'))).lower()}",
        f"retain={str(bool(getattr(args, 'retain', False))).lower()}",
    ]
    return "\n".join(lines) + "\n"


def _validate_call_report(report):
    """Fail early when the caller lost or failed to deliver call results."""
    if not isinstance(report, dict):
        raise RuntimeError("caller did not report call-reporter delivery state")
    if not report.get("drained"):
        raise RuntimeError(
            "call reporter did not drain before the caller became ready: "
            f"{json.dumps(report, sort_keys=True)}"
        )
    if report.get("dropped") or report.get("stream_errors"):
        raise RuntimeError(
            "call reporter lost or corrupted results: "
            f"{json.dumps(report, sort_keys=True)}"
        )
    if report.get("update_failures"):
        raise RuntimeError(
            "call reporter failed to update the SDK: "
            f"{json.dumps(report, sort_keys=True)}"
        )
    if not report.get("delivered"):
        raise RuntimeError(
            "call reporter delivered no results: "
            f"{json.dumps(report, sort_keys=True)}"
        )


def _write_analysis(run_dir: Path, summary: dict, manifest: dict):
    result = summary["results"][0]["status"].upper()
    lines = [
        "# Polaris Python AI Monitoring Verification",
        "",
        f"- Run directory: {run_dir}",
        f"- Run ID: {manifest.get('run_id', '')}",
        f"- Ownership ID: {manifest.get('ownership_id', '')}",
        f"- Framework: {manifest.get('framework', 'agentscope')}",
        f"- Mode: {manifest.get('mode', '')}",
        f"- Scenario: {manifest.get('scenario', '')}",
        f"- Polaris server: {manifest.get('server', '')}",
        f"- Namespace: {manifest.get('namespace', '')}",
        f"- Agent service: {manifest.get('agent_service', '')}",
        f"- MCP service: {manifest.get('mcp_service', '')}",
        f"- Started: {manifest.get('started_at', '')}",
        f"- Finished: {manifest.get('finished_at', '')}",
        f"- Exit code: {manifest.get('exit_code', '')}",
        f"- Interrupted: {manifest.get('interrupted')}",
        f"- Metrics verified: {summary.get('metrics_verified', False)}",
        f"- Series / samples: {summary.get('series', 0)} / {summary.get('samples', 0)}",
        f"- Cleanup: {json.dumps(summary.get('cleanup', {}), sort_keys=True)}",
        "",
        f"Result: {result}",
    ]
    if summary.get("error"):
        lines.extend(["", f"Error: {summary['error']}"])
    lines.extend([
        "",
        "Inspect order: run.log -> provider.log -> caller.log -> "
        "pull.metrics or push-receipts/ -> summary.json.",
    ])
    (run_dir / "analysis.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def execute(args, run_dir: Path, run_id: str) -> int:
    """Run one verification with signal-aware cleanup and summary writing."""
    previous = _install_termination_handlers()
    try:
        return _execute(args, run_dir, run_id)
    except _SignalTermination as termination:
        return _finalize_interrupted_run(
            args, run_dir, run_id, termination.signum,
        )
    finally:
        _restore_termination_handlers(previous)


def _execute(args, run_dir: Path, run_id: str) -> int:
    grpc_address, host, _ = normalize_server_address(args.polaris_server)
    args.polaris_server = grpc_address
    console_address = derive_console_address(
        host,
        args.polaris_http_port,
        args.console_address,
    )
    host = args.host or local_host(grpc_address)
    args.host = host
    ownership_id = getattr(args, "ownership_id", "") or run_id
    args.ownership_id = ownership_id
    agent_service = args.agent_service or default_service_name(ownership_id, "agent")
    mcp_service = args.mcp_service or default_service_name(ownership_id, "mcp")
    args.agent_service = agent_service
    args.mcp_service = mcp_service
    framework = getattr(args, "framework", "agentscope")
    case_name = f"{framework}/monitoring"
    remote_service = (
        getattr(args, "remote_service", "") or default_service_name(ownership_id, "remote")
        if framework == "langgraph" else ""
    )
    args.remote_service = remote_service

    started_at = utc_now()
    manifest = read_json(run_dir / "manifest.json", {}) or {}
    manifest.update({
        "run_id": run_id,
        "ownership_id": ownership_id,
        "package": manifest.get("package", run_id),
        "mode": args.mode,
        "scenario": args.scenario,
        "server": grpc_address,
        "console_address": console_address,
        "namespace": args.namespace,
        "only": case_name,
        "agent_service": agent_service,
        "mcp_service": mcp_service,
        "remote_service": remote_service,
        "framework": framework,
        "host": host,
        "started_at": started_at,
    })
    write_json(run_dir / "manifest.json", manifest)
    (run_dir / "environment.txt").write_text(
        _environment_text(
            args,
            run_id=run_id,
            ownership_id=ownership_id,
            grpc_address=grpc_address,
            console_address=console_address,
        ),
        encoding="utf-8",
    )
    print(f"Run ID: {run_id}", flush=True)
    print(f"Ownership ID: {ownership_id}", flush=True)
    print(f"Mode: {args.mode}", flush=True)
    print(f"Scenario: {args.scenario}", flush=True)
    print(f"Polaris: {grpc_address} (console {console_address})", flush=True)
    print(f"Namespace: {args.namespace}", flush=True)
    print(f"Services: agent={agent_service} mcp={mcp_service}", flush=True)

    console = None
    resource_state = None
    children: list[ChildProcess] = []
    pull_thread = None
    verified = {"series": 0, "samples": 0}
    metrics_verified = False
    error = None
    interrupted = None
    cleanup_result = {"ok": True, "remaining": [], "errors": [], "attempts": {}}
    try:
        console = ConsoleClient(console_address)
        resource_state = prepare_resources(
            console,
            args.namespace,
            ownership_id,
            agent_service,
            mcp_service,
            state_path=run_dir / "resources.json",
            **({"remote_service": remote_service} if remote_service else {}),
        )
        print("Prepared owned namespace and services", flush=True)

        relay_address = ""
        if args.mode == "push":
            address_file = run_dir / "push-relay.address"
            address_file.unlink(missing_ok=True)
            relay = start_child(
                "push-relay",
                [
                    sys.executable, "-m", "integration.monitoring.relay",
                    "--run-dir", str(run_dir),
                    "--pushgateway-address", args.pushgateway_address,
                ],
                run_dir / "push-relay.log",
            )
            children.append(relay)
            relay_address = wait_for_text(
                address_file, relay, 15, "Push relay address",
            )
            parsed = urllib.parse.urlsplit(relay_address)
            if parsed.scheme != "http" or parsed.hostname not in (
                "127.0.0.1", "localhost", "::1",
            ):
                raise RuntimeError(
                    f"Push relay unexpectedly bound to {relay_address!r}"
                )
            print(f"Push relay: {relay_address}", flush=True)

        provider_ready_path = run_dir / "provider.ready.json"
        provider_ready_path.unlink(missing_ok=True)
        provider = start_child(
            "provider",
            [
                sys.executable, "-m", "examples.agentscope.monitoring.provider",
                "--polaris-server", grpc_address,
                "--namespace", args.namespace,
                "--agent-service", agent_service,
                "--mcp-service", mcp_service,
                "--host", host,
                "--protocol-version", args.protocol_version,
                "--timeout-ms", str(args.timeout_ms),
                "--run-dir", str(run_dir / "provider"),
                "--ready-file", str(provider_ready_path),
                *(["--remote-service", remote_service] if remote_service else []),
            ],
            run_dir / "provider.log",
            new_session=bool(getattr(args, "retain", False)),
        )
        children.append(provider)
        provider_ready = wait_for_json(
            provider_ready_path,
            provider,
            args.verify_timeout,
            "monitoring endpoints registration",
        )
        print(
            "Registered deterministic endpoints: "
            f"agent={provider_ready['agent']['endpoint']} "
            f"mcp={provider_ready['mcp']['endpoint']}",
            flush=True,
        )

        caller_ready_path = run_dir / "caller.ready.json"
        caller_ready_path.unlink(missing_ok=True)
        caller_metrics_port = (
            args.metrics_port
            if args.mode == "push"
            else (args.metrics_port or pick_free_port())
        )
        caller_command = [
            sys.executable, "-m", f"examples.{framework}.monitoring.caller",
            "--polaris-server", grpc_address,
            "--namespace", args.namespace,
            "--agent-service", agent_service,
            "--mcp-service", mcp_service,
            "--mode", args.mode,
            "--scenario", args.scenario,
            "--metrics-port", str(caller_metrics_port),
            "--metrics-interval-ms", str(args.metrics_interval_ms),
            "--protocol-version", args.protocol_version,
            "--timeout-ms", str(args.timeout_ms),
            "--report-close-timeout", str(args.report_close_timeout),
            "--run-dir", str(run_dir / "caller"),
            "--ready-file", str(caller_ready_path),
        ]
        if remote_service:
            caller_command += ["--remote-service", remote_service]
        if args.mode == "push":
            caller_command += ["--pushgateway-address", relay_address]
        else:
            caller_command += ["--hold"]
        caller = start_child(
            "caller",
            caller_command,
            run_dir / "caller.log",
            new_session=bool(getattr(args, "retain", False)),
        )
        children.append(caller)
        if args.mode == "pull":
            poll_state = {}

            def poll_worker():
                try:
                    poll_state["verified"] = verify_pull(
                        run_dir,
                        caller,
                        {"metrics_port": caller_metrics_port},
                        args,
                        agent_service=agent_service,
                        mcp_service=mcp_service,
                    )
                except BaseException as poll_error:
                    poll_state["error"] = poll_error

            pull_thread = threading.Thread(
                target=poll_worker,
                name="monitoring-pull-poll",
                daemon=True,
            )
            pull_thread.start()
        caller_ready = wait_for_json(
            caller_ready_path,
            caller,
            args.verify_timeout,
            "deterministic calls",
        )
        _validate_call_report(caller_ready.get("report"))
        print("Deterministic calls completed", flush=True)

        if args.mode == "pull":
            if caller.poll() is not None:
                raise RuntimeError(
                    f"Pull caller exited unexpectedly:\n{tail(caller.log_path)}"
                )
            reported_port = caller_ready.get("metrics_port")
            if reported_port and int(reported_port) != int(caller_metrics_port):
                raise RuntimeError(
                    f"Pull caller reported port {reported_port}, expected "
                    f"{caller_metrics_port}"
                )
            pull_thread.join(timeout=args.verify_timeout)
            if pull_thread.is_alive():
                raise RuntimeError(
                    f"timed out after {args.verify_timeout:.1f}s waiting for "
                    "Pull metrics poller"
                )
            if "error" in poll_state:
                raise poll_state["error"]
            verified = poll_state["verified"]
        else:
            try:
                code = caller.wait(timeout=max(10.0, min(30.0, args.verify_timeout)))
            except subprocess.TimeoutExpired as timeout_error:
                raise RuntimeError(
                    "Push caller did not finish flushing after "
                    f"{max(10.0, min(30.0, args.verify_timeout)):.1f}s:\n"
                    f"{tail(caller.log_path)}"
                ) from timeout_error
            if code != 0:
                raise RuntimeError(
                    f"Push caller exited with code {code}:\n{tail(caller.log_path)}"
                )
            verified = verify_push(
                run_dir,
                caller,
                args,
                agent_service=agent_service,
                mcp_service=mcp_service,
            )
        metrics_verified = True
    except BaseException as caught:
        _ignore_termination_signals()
        error = caught
        if isinstance(caught, _SignalTermination):
            interrupted = caught.signum
        traceback.print_exc()
    finally:
        _ignore_termination_signals()
        if resource_state is None:
            resource_state = read_json(run_dir / "resources.json")
        keep_processes = bool(
            getattr(args, "retain", False) and error is None and metrics_verified
        )
        if keep_processes:
            retained_processes = []
            for child in children:
                if child.name in ("provider", "caller") and child.poll() is None:
                    try:
                        process = psutil.Process(child.process.pid)
                        retained_processes.append({
                            "name": child.name,
                            "pid": process.pid,
                            "created": process.create_time(),
                            "command": process.cmdline(),
                        })
                    except psutil.Error as process_error:
                        print(
                            f"WARN: failed to record retained {child.name}: {process_error}",
                            flush=True,
                        )
                    try:
                        child.stream.close()
                    except Exception:
                        pass
                else:
                    try:
                        child.terminate()
                    except Exception as cleanup_error:
                        print(
                            f"WARN: failed to stop {child.name}: {cleanup_error}",
                            flush=True,
                        )
            if retained_processes:
                write_json(
                    run_dir / "retained-processes.json",
                    {"processes": retained_processes},
                )
            cleanup_result = {
                "ok": True,
                "retained": True,
                "processes": retained_processes,
                "remaining": [
                    kind for kind in ("agent", "mcp", "remote")
                    if kind != "remote" or getattr(args, "remote_service", "")
                ],
                "errors": [],
                "attempts": {},
            }
            print(
                f"Retained monitoring processes in {run_dir}: "
                + ", ".join(
                    f"{item['name']}={item['pid']}" for item in retained_processes
                ),
                flush=True,
            )
        else:
            for child in reversed(children):
                try:
                    child.terminate()
                except Exception as cleanup_error:
                    print(f"WARN: failed to stop {child.name}: {cleanup_error}", flush=True)
        if pull_thread is not None and pull_thread.is_alive():
            pull_thread.join(timeout=2.0)
        if keep_processes:
            pass
        elif resource_state and not args.keep_remote and console is not None:
            try:
                cleanup_result = cleanup_resources(
                    console,
                    resource_state,
                    grpc_address=grpc_address,
                    timeout=15.0,
                )
            except Exception as cleanup_error:
                cleanup_result = {
                    "ok": False,
                    "remaining": ["unknown"],
                    "errors": [str(cleanup_error)],
                    "attempts": {},
                }
                print(f"WARN: resource cleanup failed: {cleanup_error}", flush=True)
        elif args.keep_remote:
            cleanup_result = {
                "ok": True,
                "skipped": True,
                "remaining": [kind for kind in ("agent", "mcp", "remote")
                              if kind != "remote" or getattr(args, "remote_service", "")],
                "errors": [],
                "attempts": {},
            }
            print(
                f"Retained owned services in {args.namespace}: "
                ", ".join(name for name in (agent_service, mcp_service, remote_service) if name),
                flush=True,
            )

    finished_at = utc_now()
    if error is None and metrics_verified and cleanup_result.get("ok"):
        exit_code = 0
    elif interrupted is not None:
        exit_code = 128 + interrupted
    else:
        exit_code = 1
    status = "passed" if exit_code == 0 else "failed"
    summary = {
        "mode": args.mode,
        "scenario": args.scenario,
        "series": verified.get("series", 0),
        "samples": verified.get("samples", 0),
        "metrics_verified": metrics_verified,
        "cleanup": cleanup_result,
        "error": "" if error is None else str(error),
        "passed": 1 if exit_code == 0 else 0,
        "failed": 0 if exit_code == 0 else 1,
        "results": [{
            "scenario": case_name,
            "run": run_id,
            "path": "summary.json",
            "entry": "monitoring",
            "code": exit_code,
            "timed_out": False,
            "interrupted": interrupted,
            "invalid": False,
            "status": status,
            "mode": args.mode,
            "scenario_name": args.scenario,
            "series": verified.get("series", 0),
            "samples": verified.get("samples", 0),
        }],
    }
    write_json(run_dir / "summary.json", summary)
    manifest.update({
        "finished_at": finished_at,
        "exit_code": exit_code,
        "interrupted": interrupted,
    })
    write_json(run_dir / "manifest.json", manifest)
    _write_analysis(run_dir, summary, manifest)

    if exit_code == 0:
        print(
            f"monitoring verification passed: {verified.get('series', 0)} series / "
            f"{verified.get('samples', 0)} samples",
            flush=True,
        )
    else:
        reason = error or (
            "cleanup failed" if not cleanup_result.get("ok") else "verification failed"
        )
        print(f"monitoring verification failed: {reason}", flush=True)
    print(f"Run directory: {run_dir}", flush=True)
    return exit_code


def _finalize_interrupted_run(
    args, run_dir: Path, run_id: str, signum: int,
) -> int:
    """Write cleanup and summary artifacts when a signal arrives before setup."""
    case_name = f"{getattr(args, 'framework', 'agentscope')}/monitoring"
    _ignore_termination_signals()
    finished_at = utc_now()
    manifest = read_json(run_dir / "manifest.json", {}) or {}
    manifest.update({
        "run_id": run_id,
        "ownership_id": manifest.get(
            "ownership_id", getattr(args, "ownership_id", "") or run_id,
        ),
        "mode": args.mode,
        "scenario": args.scenario,
        "server": args.polaris_server,
        "namespace": args.namespace,
        "only": case_name,
        "finished_at": finished_at,
        "exit_code": 128 + signum,
        "interrupted": signum,
    })
    cleanup_result = {"ok": True, "remaining": [], "errors": [], "attempts": {}}
    resources = read_json(run_dir / "resources.json")
    if resources and not args.keep_remote:
        try:
            grpc_address, host, _ = normalize_server_address(args.polaris_server)
            console = ConsoleClient(
                derive_console_address(
                    host, args.polaris_http_port, args.console_address,
                )
            )
            cleanup_result = cleanup_resources(
                console, resources, grpc_address=grpc_address, timeout=15.0,
            )
        except Exception as cleanup_error:
            cleanup_result = {
                "ok": False,
                "remaining": ["unknown"],
                "errors": [str(cleanup_error)],
                "attempts": {},
            }
    elif args.keep_remote:
        cleanup_result = {
            "ok": True,
            "skipped": True,
            "remaining": [kind for kind in ("agent", "mcp", "remote")
                              if kind != "remote" or getattr(args, "remote_service", "")],
            "errors": [],
            "attempts": {},
        }
    exit_code = 128 + signum
    summary = {
        "mode": args.mode,
        "scenario": args.scenario,
        "series": 0,
        "samples": 0,
        "metrics_verified": False,
        "cleanup": cleanup_result,
        "error": f"received signal {signum}",
        "passed": 0,
        "failed": 1,
        "results": [{
            "scenario": case_name,
            "run": run_id,
            "path": "summary.json",
            "entry": "monitoring",
            "code": exit_code,
            "timed_out": False,
            "interrupted": signum,
            "invalid": False,
            "status": "failed",
            "mode": args.mode,
            "scenario_name": args.scenario,
            "series": 0,
            "samples": 0,
        }],
    }
    write_json(run_dir / "summary.json", summary)
    write_json(run_dir / "manifest.json", manifest)
    _write_analysis(run_dir, summary, manifest)
    print(f"monitoring verification interrupted by signal {signum}", flush=True)
    print(f"Run directory: {run_dir}", flush=True)
    return exit_code


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description=(
            "Verify v2 A2A and MCP call monitoring against a real Polaris server "
            "(local Pull/Push or cloud Push)"
        )
    )
    result.add_argument(
        "--mode",
        choices=("pull", "push"),
        default="pull",
        help="monitoring export mode; default: pull",
    )
    result.add_argument(
        "--polaris-server",
        default=(
            os.getenv("POLARIS_SERVER")
            or os.getenv("POLARIS_SERVER_ADDRESS")
            or ""
        ),
        help="Polaris host or host:port; default: POLARIS_SERVER",
    )
    result.add_argument("--polaris-http-port", type=int, default=8090)
    result.add_argument(
        "--console-address",
        default=os.getenv("POLARIS_CONSOLE_ADDRESS", ""),
    )
    result.add_argument(
        "--namespace",
        default=os.getenv("POLARIS_E2E_NAMESPACE", "polaris-python-ai-integration"),
    )
    result.add_argument("--scenario", choices=("success", "mixed"), default="mixed")
    result.add_argument(
        "--pushgateway-address",
        default=os.getenv("POLARIS_PUSHGATEWAY_ADDRESS", ""),
    )
    result.add_argument("--framework", choices=("agentscope", "langgraph"), default="agentscope")
    result.add_argument("--remote-service", default="")
    result.add_argument("--agent-service", default="")
    result.add_argument("--mcp-service", default="")
    result.add_argument("--host", default="")
    result.add_argument("--metrics-port", type=int, default=0)
    result.add_argument("--metrics-interval-ms", type=int, default=1000)
    result.add_argument("--timeout-ms", type=int, default=15000)
    result.add_argument("--report-close-timeout", type=float, default=10.0)
    result.add_argument("--protocol-version", default=MCP_PROTOCOL_VERSION)
    result.add_argument(
        "--verify-timeout",
        type=float,
        default=90.0,
        help="per-stage monitoring verification timeout in seconds; default: 90",
    )
    result.add_argument("--run-id", default="")
    result.add_argument(
        "--ownership-id",
        default="",
        help="unique service ownership ID; defaults to --run-id",
    )
    result.add_argument("--run-dir", type=Path)
    result.add_argument("--keep-remote", action="store_true")
    result.add_argument(
        "--retain",
        action="store_true",
        help="keep provider and caller processes running until monitoring cleanup",
    )
    return result


def validate_args(args) -> argparse.Namespace:
    if not args.polaris_server:
        raise SystemExit("--polaris-server or POLARIS_SERVER is required")
    if not args.namespace or args.namespace.strip() == "default":
        raise SystemExit("--namespace must be a non-default isolated namespace")
    args.namespace = args.namespace.strip()
    if args.mode == "push":
        if not args.pushgateway_address:
            raise SystemExit(
                "--pushgateway-address or POLARIS_PUSHGATEWAY_ADDRESS is required "
                "in push mode"
            )
        if not args.pushgateway_address.startswith(("http://", "https://")):
            raise SystemExit("--pushgateway-address must start with http:// or https://")
    if args.metrics_interval_ms < 1000:
        raise SystemExit("--metrics-interval-ms must be >= 1000")
    if args.metrics_port < 0 or args.metrics_port > 65535:
        raise SystemExit("--metrics-port must be 0..65535")
    if args.verify_timeout <= 0:
        raise SystemExit("--verify-timeout must be positive")
    if args.timeout_ms < 1000:
        raise SystemExit("--timeout-ms must be >= 1000")
    if args.report_close_timeout <= 0:
        raise SystemExit("--report-close-timeout must be positive")
    if args.ownership_id and any(
        not (char.isalnum() or char in "._-") for char in args.ownership_id
    ):
        raise SystemExit(
            "--ownership-id may contain only letters, digits, dot, underscore, dash"
        )
    if args.run_id and any(
        not (char.isalnum() or char in "._-") for char in args.run_id
    ):
        raise SystemExit("--run-id may contain only letters, digits, dot, underscore, dash")
    for name, value in (
        ("--agent-service", args.agent_service),
        ("--mcp-service", args.mcp_service),
        ("--remote-service", args.remote_service),
    ):
        if value and (
            len(value) > 128
            or any(not (char.isalnum() or char in "._-") for char in value)
        ):
            raise SystemExit(f"{name} contains unsupported characters or is too long")
    return args


def _prepare_run_dir(args, run_id: str) -> Path:
    """Resolve a new run directory, refusing stale verification artifacts."""
    if args.run_dir is None:
        run_dir = LOG_BASE / f"{run_id}-{args.mode}"
        if run_dir.exists():
            run_dir = LOG_BASE / f"{run_id}-{args.mode}-{int(time.time() * 1000)}"
    else:
        run_dir = args.run_dir.resolve()
        if run_dir.exists():
            if not run_dir.is_dir():
                raise SystemExit(f"--run-dir is not a directory: {run_dir}")
            entries = list(run_dir.iterdir())
            allowed_names = {"manifest.json", "console.log"}
            unexpected = [
                path for path in entries
                if path.name not in allowed_names
                or path.is_symlink()
                or not path.is_file()
            ]
            if unexpected:
                raise SystemExit(
                    "--run-dir must be empty or contain only wrapper "
                    f"manifest.json/console.log: {run_dir}"
                )
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def main(argv=None) -> int:
    args = validate_args(parser().parse_args(argv))
    run_id = args.run_id or generate_run_id()
    args.run_id = run_id
    run_dir = _prepare_run_dir(args, run_id)
    with capture_run_log(run_dir / "run.log"):
        return execute(args, run_dir, run_id)


if __name__ == "__main__":
    raise SystemExit(main())
