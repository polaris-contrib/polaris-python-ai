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

"""Serve deterministic A2A and MCP endpoints registered in Polaris."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
from contextlib import nullcontext
from pathlib import Path

import uvicorn
from polaris.api.config import init_context_by_config
from polaris.api.log import LogOptions
from polaris.api.provider import ProviderAPI
from polaris.pkg.config.api import Configuration
from polaris.pkg.model.contract import (
    ServiceContract,
    ServiceFeature,
    ServiceFeatureStatus,
    ServiceFeatureType,
)
from polaris.pkg.model.server import (
    InstanceDeRegisterRequest,
    InstanceRegisterRequest,
)

from examples._monitoring import _install_stop_handlers, _write_ready
from examples._support import get_local_host
from examples.agentscope.monitoring.scenario import (
    MCP_ENDPOINT_PATH,
    MCP_PROTOCOL,
    MCP_PROTOCOL_VERSION,
    MCP_VERSION,
    create_scenario_a2a_app,
    create_scenario_mcp_app,
    create_scenario_mcp_server,
)
from polaris_ai.a2a import PolarisA2ARegistrar, PolarisA2AServerRegistration

logger = logging.getLogger(__name__)


def build_provider_configuration(server: str, run_dir: Path) -> Configuration:
    """Build an isolated provider context without call-metric reporting."""
    config = Configuration()
    config.set_default()
    config.get_global().get_server_connector().addresses = [server]
    token = os.getenv("POLARIS_TOKEN", "")
    if token:
        config.get_global().get_server_connector().token = token
    config.get_global().get_admin().host = "127.0.0.1"
    config.get_global().get_admin().port = 0
    config.get_global().get_stat_reporter().enable = False
    config.get_global().get_event_reporter().enable = False
    config.get_consumer().get_local_cache().persist_dir = str(run_dir / "cache")
    config.get_ai().get_skill().get_server_connector().persist_dir = str(
        run_dir / "skill-cache"
    )
    return config


def _mcp_contract(namespace: str, service: str) -> ServiceContract:
    features = [
        ServiceFeature(
            type=ServiceFeatureType.MCP_TOOL,
            name=name,
            description=f"Deterministic {name} Tool",
            content=json.dumps({"name": name}, separators=(",", ":")),
            status=ServiceFeatureStatus.ENABLED,
        )
        for name in ("search", "lookup")
    ]
    return ServiceContract(
        namespace=namespace,
        service=service,
        protocol=MCP_PROTOCOL,
        version=MCP_VERSION,
        service_features=features,
    )


def _listener(host: str, port: int = 0) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    return socket.create_server((host, port), family=family)


def _endpoint(host: str, port: int, path: str) -> str:
    display_host = f"[{host}]" if ":" in host else host
    return f"http://{display_host}:{port}{path}"


async def _wait_until_started(server: uvicorn.Server, task: asyncio.Task, name: str):
    async with asyncio.timeout(10):
        while not server.started:
            if task.done():
                await task
                raise RuntimeError(f"{name} server stopped before startup")
            await asyncio.sleep(0.01)


async def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Register deterministic A2A and MCP endpoints for monitoring verification"
    )
    parser.add_argument("--polaris-server", required=True)
    parser.add_argument("--namespace", default="polaris-python-ai-integration")
    parser.add_argument("--agent-service", required=True)
    parser.add_argument("--mcp-service", required=True)
    parser.add_argument("--remote-service", default="")
    parser.add_argument("--host")
    parser.add_argument("--ttl", type=int, default=5)
    parser.add_argument("--registration-port", type=int, default=1)
    parser.add_argument("--protocol-version", default=MCP_PROTOCOL_VERSION)
    parser.add_argument("--timeout-ms", type=int, default=15000)
    parser.add_argument("--run-dir", type=Path, default=Path(".monitoring-provider"))
    parser.add_argument("--ready-file", type=Path)
    args = parser.parse_args(argv)

    run_dir = args.run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    host = args.host or get_local_host(args.polaris_server)

    config = build_provider_configuration(args.polaris_server, run_dir)
    config.get_global().get_api().timeout = args.timeout_ms
    sdk = await asyncio.to_thread(
        init_context_by_config,
        config,
        log_options=LogOptions(level="info", log_dir=run_dir / "polaris"),
    )
    provider = ProviderAPI(sdk)
    a2a_listener = None
    mcp_listener = None
    remote_listener = None
    mcp_port = 0
    a2a_registration = None
    mcp_registered = None
    mcp_request = None
    remote_registrar = None
    remote_ready = None
    server_tasks = {}
    stop = asyncio.Event()
    _install_stop_handlers(stop)
    try:
        a2a_listener = _listener(host, 0)
        mcp_listener = _listener(host, 0)
        a2a_port = a2a_listener.getsockname()[1]
        mcp_port = mcp_listener.getsockname()[1]
        a2a_endpoint = _endpoint(host, a2a_port, "/")
        mcp_endpoint = _endpoint(host, mcp_port, MCP_ENDPOINT_PATH)

        a2a_app, a2a_card = create_scenario_a2a_app(
            args.agent_service,
            a2a_endpoint,
        )
        scenario_mcp = create_scenario_mcp_server(args.mcp_service)
        mcp_app = create_scenario_mcp_app(scenario_mcp, host=host)

        a2a_server = uvicorn.Server(
            uvicorn.Config(a2a_app, log_level="info", access_log=False)
        )
        mcp_server = uvicorn.Server(
            uvicorn.Config(mcp_app, log_level="info", access_log=False)
        )
        endpoints = [(a2a_server, a2a_listener, "A2A"), (mcp_server, mcp_listener, "MCP")]
        if args.remote_service:
            from examples.langgraph.remote_graph.provider.server import create_server
            from polaris_ai.langgraph import LangGraphTransport, PolarisLangGraphRegistrar

            remote_app = create_server(args.remote_service, args.remote_service)
            remote_listener = _listener(host)
            remote_server = uvicorn.Server(
                uvicorn.Config(remote_app, log_level="info", access_log=False),
            )
            endpoints.append((remote_server, remote_listener, "Runs"))
        for server, listener, name in endpoints:
            # Newer Uvicorn uses capture_signals rather than install_signal_handlers.
            server.install_signal_handlers = lambda: None
            server.capture_signals = nullcontext
            task = asyncio.create_task(server.serve(sockets=[listener]), name=f"monitoring-{name}")
            server_tasks[task] = (server, listener, name)
        await asyncio.gather(*(
            _wait_until_started(server, task, name)
            for task, (server, _listener_socket, name) in server_tasks.items()
        ))

        service_token = (
            os.getenv("POLARIS_E2E_SERVICE_TOKEN")
            or os.getenv("POLARIS_SERVICE_TOKEN")
            or os.getenv("POLARIS_TOKEN", "")
        )
        registrar = PolarisA2ARegistrar(
            sdk,
            args.namespace,
            service_token=service_token,
            ttl=args.ttl,
            registration_port=args.registration_port,
        )
        a2a_registration = PolarisA2AServerRegistration(registrar, a2a_card)
        await a2a_registration.async_start()
        registered_a2a = registrar.registered[0] if registrar.registered else None
        if args.remote_service:
            remote_port = remote_listener.getsockname()[1]
            remote_registrar = PolarisLangGraphRegistrar(
                sdk, args.namespace, service_token=service_token, ttl=args.ttl,
            )
            (registered_remote,) = await remote_registrar.async_register(
                args.remote_service,
                [LangGraphTransport(host, remote_port, graph_id=args.remote_service)],
                version="1.0.0",
            )
            remote_ready = {
                "service": args.remote_service,
                "port": remote_port,
                "instance_id": registered_remote.instance_id,
            }

        mcp_request = InstanceRegisterRequest(
            namespace=args.namespace,
            service=args.mcp_service,
            service_token=service_token,
            host=host,
            port=mcp_port,
            version=MCP_VERSION,
            protocol=MCP_PROTOCOL,
            metadata={
                "mcp-server-name": args.mcp_service,
                "mcp-protocol-version": args.protocol_version,
                "mcp-endpoint-path": MCP_ENDPOINT_PATH,
                "mcp-scheme": "http",
            },
            ttl=args.ttl,
        )
        mcp_registered = await asyncio.to_thread(
            provider.register_instance,
            mcp_request,
        )
        await asyncio.to_thread(
            provider.report_service_contract,
            _mcp_contract(args.namespace, args.mcp_service),
        )

        ready = {
            "host": host,
            "agent": {
                "service": args.agent_service,
                "endpoint": a2a_endpoint,
                "port": a2a_port,
                "registration_port": args.registration_port,
                "instance_id": (
                    registered_a2a.instance_id if registered_a2a else ""
                ),
            },
            "mcp": {
                "service": args.mcp_service,
                "endpoint": mcp_endpoint,
                "port": mcp_port,
                "instance_id": mcp_registered.instance_id,
                "protocol_version": args.protocol_version,
            },
        }
        if remote_ready is not None:
            ready["remote"] = remote_ready
        _write_ready(args.ready_file, ready)
        print(
            "monitoring endpoints ready: "
            f"agent={a2a_endpoint} mcp={mcp_endpoint}",
            flush=True,
        )

        stop_task = asyncio.create_task(stop.wait(), name="monitoring-stop")
        done, _ = await asyncio.wait(
            {stop_task, *server_tasks},
            return_when=asyncio.FIRST_COMPLETED,
        )
        stop_task.cancel()
        await asyncio.gather(stop_task, return_exceptions=True)
        for task, (_server, _socket, name) in server_tasks.items():
            if task in done and not task.cancelled():
                error = task.exception()
                if error is not None:
                    raise RuntimeError(f"{name} server failed: {error}") from error
                if not stop.is_set():
                    raise RuntimeError(f"{name} server stopped unexpectedly")
    finally:
        if a2a_registration is not None:
            try:
                await a2a_registration.async_close()
            except Exception as error:
                logger.warning("Failed to deregister A2A endpoint: %s", error)
        if mcp_registered is not None and mcp_request is not None:
            try:
                await asyncio.to_thread(
                    provider.deregister_instance,
                    InstanceDeRegisterRequest(
                        service=args.mcp_service,
                        service_token=mcp_request.service_token,
                        namespace=args.namespace,
                        host=host,
                        port=mcp_port,
                        instance_id=mcp_registered.instance_id,
                    ),
                )
            except Exception as error:
                logger.warning("Failed to deregister MCP endpoint: %s", error)
        if remote_registrar is not None:
            await remote_registrar.async_close()
        for server, _socket, _name in server_tasks.values():
            server.should_exit = True
        await asyncio.gather(*server_tasks, return_exceptions=True)
        for listener in (a2a_listener, mcp_listener, remote_listener):
            if listener is not None:
                listener.close()
        try:
            await asyncio.to_thread(sdk.destroy)
        except Exception as error:
            logger.warning("Failed to destroy provider SDK context: %s", error)


if __name__ == "__main__":
    asyncio.run(main())
