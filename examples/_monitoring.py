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

"""SDK configuration, caller arguments and lifecycle helpers for monitoring examples."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
from pathlib import Path

from polaris.pkg.config.api import Configuration
from polaris.pkg.config.stat_reporter import PrometheusConfig

from polaris_ai.monitoring import require_v2_monitoring_support

MCP_PROTOCOL_VERSION = "2025-06-18"


class NonStreamingResolverView:
    """Expose the discovered card as non-streaming for one verification caller.

    AgentScope selects JSON-RPC SendMessage versus SendStreamingMessage from the
    card's streaming capability. Presenting a non-streaming view lets the
    verification exercise both wire methods against the same registered Agent
    without changing the endpoint's real card.
    """

    def __init__(self, resolver):
        self._resolver = resolver
        self.namespace = resolver.namespace
        self.consumer = resolver.consumer

    async def async_resolve_card(self, agent_name: str, **kwargs):
        resolved = await self._resolver.async_resolve_card(agent_name, **kwargs)
        view = resolved.copy()
        view.card.capabilities.streaming = False
        return view

    def invalidate(self, *args, **kwargs):
        return self._resolver.invalidate(*args, **kwargs)

    async def async_close(self):
        return await self._resolver.async_close()


def build_caller_configuration(
    *,
    polaris_server: str,
    mode: str,
    metrics_port: int,
    metrics_interval_ms: int,
    pushgateway_address: str = "",
    timeout_ms: int = 15000,
    run_dir: Path | None = None,
) -> Configuration:
    """Create the monitoring-enabled SDK configuration for the caller."""
    if mode not in ("pull", "push"):
        raise ValueError("mode must be pull or push")
    if mode == "push" and not pushgateway_address:
        raise ValueError("pushgateway_address is required in push mode")
    require_v2_monitoring_support()
    config = Configuration()
    config.set_default()
    config.get_global().get_server_connector().addresses = [polaris_server]
    token = os.getenv("POLARIS_TOKEN", "")
    if token:
        config.get_global().get_server_connector().token = token
    config.get_global().get_api().timeout = timeout_ms
    config.get_global().get_admin().host = "127.0.0.1"
    config.get_global().get_admin().port = metrics_port if mode == "pull" else 0
    config.get_global().get_event_reporter().enable = False

    stat_reporter = config.get_global().get_stat_reporter()
    stat_reporter.enable = True
    stat_reporter.chain = ["prometheus"]
    prometheus = PrometheusConfig(
        type=mode,
        path="/metrics",
        report_version=2,
        interval=max(1000, metrics_interval_ms),
    )
    if mode == "push":
        prometheus.address = [pushgateway_address]
    stat_reporter.plugin["prometheus"] = prometheus
    if run_dir is not None:
        config.get_consumer().get_local_cache().persist_dir = str(run_dir / "cache")
        config.get_ai().get_skill().get_server_connector().persist_dir = str(
            run_dir / "skill-cache"
        )
    return config


def _write_ready(path: Path | None, payload: dict):
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _install_stop_handlers(stop: asyncio.Event):
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            signal.signal(
                sig,
                lambda *_args, event=stop: loop.call_soon_threadsafe(event.set),
            )


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="Invoke deterministic Agent and MCP calls with v2 monitoring"
    )
    result.add_argument("--polaris-server", required=True)
    result.add_argument("--namespace", default="polaris-python-ai-integration")
    result.add_argument("--agent-service", required=True)
    result.add_argument("--mcp-service", required=True)
    result.add_argument("--mode", choices=("pull", "push"), default="pull")
    result.add_argument("--scenario", choices=("success", "mixed"), default="mixed")
    result.add_argument("--metrics-port", type=int, default=0)
    result.add_argument("--metrics-interval-ms", type=int, default=1000)
    result.add_argument("--pushgateway-address", default="")
    result.add_argument("--protocol-version", default=MCP_PROTOCOL_VERSION)
    result.add_argument("--timeout-ms", type=int, default=15000)
    result.add_argument("--report-close-timeout", type=float, default=10.0)
    result.add_argument("--run-dir", type=Path, default=Path(".monitoring-caller"))
    result.add_argument("--ready-file", type=Path)
    result.add_argument("--hold", action="store_true")
    return result
