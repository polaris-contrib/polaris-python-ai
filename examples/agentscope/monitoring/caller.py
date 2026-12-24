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

"""Drive the deterministic Agent and MCP calls through a real Polaris context."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import os
import signal
from pathlib import Path

from agentscope.message import Msg, ToolResultState, UserMsg
from polaris.api.config import init_context_by_config
from polaris.api.consumer import ConsumerAPI
from polaris.api.log import LogOptions
from polaris.pkg.config.api import Configuration
from polaris.pkg.config.stat_reporter import PrometheusConfig
from polaris.pkg.model.contract import GetServiceContractRequest

from examples.agentscope.monitoring.scenario import (
    MCP_PROTOCOL,
    MCP_PROTOCOL_VERSION,
    MCP_VERSION,
)
from polaris_ai.a2a import PolarisA2AResolver
from polaris_ai.agentscope import PolarisMCPResolver
from polaris_ai.agentscope.a2a import PolarisA2AAgent
from polaris_ai.metrics import PolarisCallReporter, close_reporter
from polaris_ai.monitoring import require_v2_monitoring_support

logger = logging.getLogger(__name__)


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


async def _wait_for_services(
    resolver,
    mcp_resolver,
    mcp_consumer,
    *,
    agent_service: str,
    mcp_service: str,
    namespace: str,
    protocol_version: str,
    timeout: float,
):
    deadline = asyncio.get_running_loop().time() + timeout
    last_error = None
    while asyncio.get_running_loop().time() < deadline:
        try:
            await resolver.async_resolve_card(agent_service, caller_key="probe")
            candidates = await mcp_resolver.async_candidates(
                mcp_service,
                protocol_version=protocol_version,
            )
            if candidates:
                contract = await mcp_consumer.async_get_service_contract(
                    GetServiceContractRequest(
                        namespace=namespace,
                        service=mcp_service,
                        protocol=MCP_PROTOCOL,
                        version=MCP_VERSION,
                        timeout=3000,
                    )
                )
                if contract is not None:
                    return
                last_error = "MCP Service Contract is not visible yet"
        except Exception as error:
            last_error = error
        await asyncio.sleep(0.25)
    raise TimeoutError(
        f"Timed out waiting for {agent_service} and {mcp_service}: {last_error}"
    )


def _reply_text(message: Msg) -> str:
    text = message.get_text_content()
    return text or ""


async def _call_agent_success(agent, message: str) -> str:
    reply = await agent.reply(UserMsg(name="user", content=message))
    return _reply_text(reply)


async def _call_agent_stream(agent, message: str) -> str:
    final = None
    async for event in agent.reply_stream(
        UserMsg(name="user", content=message),
        yield_final_msg=True,
    ):
        if isinstance(event, Msg):
            final = event
    if final is None:
        raise RuntimeError("Streaming Agent did not produce a final message")
    return _reply_text(final)


async def _call_agent_failure(agent, message: str, expected_status: int):
    try:
        await agent.reply(UserMsg(name="user", content=message))
    except Exception as error:
        if str(expected_status) not in str(error):
            raise RuntimeError(
                f"Agent {message!r} failed without HTTP {expected_status}: {error}"
            ) from error
        return
    raise RuntimeError(f"Agent {message!r} unexpectedly succeeded")


def _mcp_result_is_error(result) -> bool:
    state = getattr(result, "state", None)
    if state in (
        ToolResultState.ERROR,
        ToolResultState.INTERRUPTED,
        ToolResultState.DENIED,
    ):
        return True
    return bool(
        getattr(result, "is_error", False)
        or getattr(result, "isError", False)
    )


async def _call_mcp_tool(client, name: str, status: str):
    tool = await client.get_tool(name)
    result = await tool.call(status=status)
    if inspect.isasyncgen(result) or hasattr(result, "__anext__"):
        last = None
        async for chunk in result:
            last = chunk
        result = last
    return result


async def _call_mcp_success(client, name: str, status: str = ""):
    result = await _call_mcp_tool(client, name, status)
    if _mcp_result_is_error(result):
        raise RuntimeError(f"MCP Tool {name!r} status={status!r} returned an error")
    return result


async def _call_mcp_failure(client, name: str, status: str, expected_status: int):
    try:
        result = await _call_mcp_tool(client, name, status)
    except Exception as error:
        logger.debug(
            "Expected MCP Tool failure: tool=%s status=%s expectedHttp=%d error=%r",
            name, status, expected_status, error,
        )
        return
    raise RuntimeError(
        f"MCP Tool {name!r} status={status!r} unexpectedly returned {result!r}"
    )


async def _call_mcp_tool_error(client, name: str):
    result = await _call_mcp_tool(client, name, "tool-error")
    if not _mcp_result_is_error(result):
        raise RuntimeError(
            f"MCP Tool {name!r} status='tool-error' did not return an error result"
        )


async def run(args) -> dict:
    run_dir = args.run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    config = build_caller_configuration(
        polaris_server=args.polaris_server,
        mode=args.mode,
        metrics_port=args.metrics_port,
        metrics_interval_ms=args.metrics_interval_ms,
        pushgateway_address=args.pushgateway_address or "",
        timeout_ms=args.timeout_ms,
        run_dir=run_dir,
    )
    sdk = await asyncio.to_thread(
        init_context_by_config,
        config,
        log_options=LogOptions(level="info", log_dir=run_dir / "polaris"),
    )
    consumer = ConsumerAPI(sdk)
    reporter = PolarisCallReporter(consumer, args.namespace)
    mcp_client = None
    message_agent = None
    streaming_agent = None
    calls = {}
    destroyed = False
    try:
        try:
            streaming_resolver = PolarisA2AResolver(
                sdk,
                args.namespace,
                timeout=args.timeout_ms,
            )
            message_resolver = PolarisA2AResolver(
                sdk,
                args.namespace,
                timeout=args.timeout_ms,
            )
            mcp_resolver = PolarisMCPResolver(
                sdk,
                args.namespace,
                protocol_version=args.protocol_version,
                timeout=min(30.0, args.timeout_ms / 1000),
            )
            await _wait_for_services(
                streaming_resolver,
                mcp_resolver,
                consumer,
                agent_service=args.agent_service,
                mcp_service=args.mcp_service,
                namespace=args.namespace,
                protocol_version=args.protocol_version,
                timeout=args.timeout_ms / 1000,
            )

            streaming_agent = PolarisA2AAgent(
                streaming_resolver,
                args.agent_service,
                reporter=reporter,
                caller_key="monitoring-streaming",
            )
            message_agent = PolarisA2AAgent(
                NonStreamingResolverView(message_resolver),
                args.agent_service,
                reporter=reporter,
                caller_key="monitoring-message",
            )
            mcp_client = await mcp_resolver.async_create_toolkit_client(
                args.mcp_service,
                protocol_version=args.protocol_version,
            )

            if args.scenario == "success":
                calls["agent_send_message"] = await _call_agent_success(message_agent, "fast")
                calls["agent_stream"] = await _call_agent_stream(streaming_agent, "fast")
                await _call_mcp_success(mcp_client, "search")
                calls["mcp_search"] = "success"
                await _call_mcp_success(mcp_client, "lookup")
                calls["mcp_lookup"] = "success"
            else:
                calls["agent_fast"] = await _call_agent_success(message_agent, "fast")
                calls["agent_slow"] = await _call_agent_success(message_agent, "slow")
                calls["agent_stream"] = await _call_agent_stream(streaming_agent, "fast")
                await _call_agent_failure(message_agent, "forbidden", 403)
                await _call_agent_failure(message_agent, "unavailable", 503)
                calls["agent_failures"] = ["403", "503"]
                await _call_mcp_success(mcp_client, "search")
                await _call_mcp_success(mcp_client, "search", "slow")
                await _call_mcp_failure(mcp_client, "search", "forbidden", 403)
                await _call_mcp_failure(mcp_client, "search", "unavailable", 503)
                await _call_mcp_tool_error(mcp_client, "lookup")
                calls["mcp_search"] = "mixed"
                calls["mcp_lookup"] = "tool-error"
        finally:
            if mcp_client is not None:
                try:
                    await mcp_client.close()
                except Exception as error:
                    logger.warning("Failed to close MCP client: %s", error)
            if message_agent is not None:
                try:
                    await message_agent.aclose()
                except Exception as error:
                    logger.warning("Failed to close message A2A agent: %s", error)
            if streaming_agent is not None:
                try:
                    await streaming_agent.aclose()
                except Exception as error:
                    logger.warning("Failed to close streaming A2A agent: %s", error)
            try:
                report_drained = await close_reporter(
                    reporter, args.report_close_timeout,
                )
            except Exception as error:
                logger.warning("Failed to close call reporter: %s", error)
                report_drained = False

        stat_reporter = getattr(sdk.get_engine(), "stat_reporter", None)
        metrics_port = getattr(stat_reporter, "port", None)
        ready = {
            "mode": args.mode,
            "scenario": args.scenario,
            "metrics_port": metrics_port,
            "metrics_url": (
                f"http://127.0.0.1:{metrics_port}/metrics"
                if args.mode == "pull" and metrics_port
                else ""
            ),
            "calls": calls,
            "report": {
                **reporter.stats(),
                "drained": report_drained,
            },
        }
        stop = asyncio.Event()
        _install_stop_handlers(stop)
        _write_ready(args.ready_file, ready)
        print("Calls completed", flush=True)

        if args.hold:
            await stop.wait()
        await asyncio.to_thread(sdk.destroy)
        destroyed = True
        if args.mode == "push":
            print("Push flush completed", flush=True)
        return ready
    finally:
        if not destroyed:
            try:
                await asyncio.to_thread(sdk.destroy)
            except Exception as error:
                logger.warning("Failed to destroy caller SDK context: %s", error)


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


async def main(argv=None):
    args = parser().parse_args(argv)
    if args.report_close_timeout <= 0:
        raise SystemExit("--report-close-timeout must be positive")
    await run(args)


if __name__ == "__main__":
    asyncio.run(main())
