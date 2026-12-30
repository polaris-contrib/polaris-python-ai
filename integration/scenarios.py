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

"""Run AI SDK integration cases against local or real Polaris services."""

# Direct script execution adds the checkout before importing local modules.
# ruff: noqa: E402

import argparse
import asyncio
import contextlib
import importlib
import json
import os
import signal
import socket
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src"), str(REPO)]

import httpx
import psutil
from a2a.client import ClientConfig, ClientFactory
from a2a.types import AgentCard
from agentscope.agent import A2AAgent
from agentscope.message import UserMsg
from agentscope.tool import Toolkit
from polaris.api.agent_discovery import AgentDiscoveryAPI
from polaris.api.consumer import ConsumerAPI
from polaris.api.skill import SkillAPI
from polaris.pkg.model.agent_discovery import (
    DiscoverAgentInstancesRequest,
    GetAgentServicesRequest,
)
from polaris.pkg.model.error import SDKError
from polaris.pkg.model.service import GetAllInstancesRequest
from polaris.pkg.model.skill import SkillListRequest

from examples._support import get_local_host
from examples.agentscope import _common
from examples.agentscope.a2a.console_consumer import main as console_consumer_demo
from examples.agentscope.a2a.consumer import main as consumer_demo
from examples.agentscope.a2a.provider import main as provider_demo
from examples.agentscope.a2a.state_resume import main as state_resume_demo
from examples.agentscope.a2a.streaming_provider import main as streaming_provider_demo
from examples.agentscope.agent_service import main as agent_service_demo
from examples.agentscope.mcp import main as mcp_demo
from examples.agentscope.mcp.agent import main as mcp_agent_demo
from examples.agentscope.runtime import main as runtime_demo
from examples.agentscope.runtime.multi_agent import main as runtime_multi_demo
from examples.agentscope.skill.console_agent import main as skill_console_demo
from examples.agentscope.skill.dynamic_agent import main as agentscope_dynamic_agent
from examples.agentscope.skill.mounted import main as mounted_demo
from examples.agentscope.skill.published import main as published_demo
from examples.langgraph.a2a.consumer import main as langgraph_a2a_consumer
from examples.langgraph.a2a.provider import main as langgraph_a2a_provider
from examples.langgraph.mcp import main as langgraph_mcp
from examples.langgraph.mcp.agent import main as langgraph_mcp_agent
from examples.langgraph.skill.dynamic_agent import main as langgraph_dynamic_agent
from integration.stub import RegistryStub, offline_registry
from integration.support import (
    capture_owned_service_identity,
    e2e_namespace,
    ensure_ai_agent_service,
    record_external_process,
    record_owned_instance,
    record_owned_service,
    update_service_skill_mounts,
    verification_directory,
)
from polaris_ai.a2a import PolarisAutoDiscovery, new_chain_context
from polaris_ai.a2a._card import decode_card
from polaris_ai.a2a.chain import A2AChainContext
from polaris_ai.agentscope import PolarisSkillLoader
from polaris_ai.langgraph import PolarisLangGraphContext

auto_discovery_provider = importlib.import_module(
    "examples.agentscope.a2a-auto-discovery.provider.main",
)
auto_discovery_coordinator = importlib.import_module(
    "examples.agentscope.a2a-auto-discovery.coordinator.main",
)

RETAIN_ENV = "POLARIS_E2E_RETAIN"


def required_environment(demo):
    address = (
        os.getenv("POLARIS_SERVER_ADDRESS") or os.getenv("POLARIS_SERVER_ADDRESSES", "")
    ).strip()
    if not address:
        raise ValueError("POLARIS_SERVER_ADDRESS is required for real-service verification")
    address = address.split(",", 1)[0].strip()
    token = os.getenv("POLARIS_E2E_SERVICE_TOKEN") or os.getenv("POLARIS_SERVICE_TOKEN", "")
    if demo == "mounted" and not os.getenv("POLARIS_AGENT_SERVICE"):
        raise ValueError("POLARIS_AGENT_SERVICE must identify a service with mounted Skills")
    if demo in ("mcp", "langgraph-mcp") and not os.getenv("POLARIS_MCP_SERVICE"):
        raise ValueError("POLARIS_MCP_SERVICE must identify an MCP Server")
    return address, token


def scenario_environment(address):
    from polaris.pkg.model.util import get_ip_from_int_with_port

    host, _ = get_ip_from_int_with_port(address)
    host = f"[{host}]" if ":" in host else host
    return {
        "POLARIS_E2E": "1",
        "POLARIS_DEMO_OFFLINE": "0",
        "POLARIS_SERVER_ADDRESS": address,
        "POLARIS_SERVER_ADDRESSES": address,
        "POLARIS_SERVER": address,
        "POLARIS_EVENT_REPORTER_ENABLE": "1",
        "POLARIS_EVENT_REPORTER_ADDRESS": f"{host}:9091",
        "POLARIS_EVENT_REPORTER_PUSH_INTERVAL": "250",
        "POLARIS_EVENT_REPORTER_MAX_RETRIES": "3",
        "POLARIS_EVENT_REPORTER_RETRY_INTERVAL": "100",
    }


def service_name(kind="a2a"):
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
    return f"agentscope-{kind}-{timestamp}"


def langgraph_service_name(kind):
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
    return f"langgraph-{kind}-{timestamp}"


def registration_host(address, stub):
    """Use the TCP source IP for real registrations and loopback only for offline stubs."""
    return get_local_host(address) if stub is None else "127.0.0.1"


def own_service(address, namespace, service):
    """Persist the exact remote service created by this verification run."""
    return record_owned_service(
        os.environ["POLARIS_DEMO_DIRECTORY"], address, namespace, service,
    )


def record_ownership(ownership, instance_id, token=""):
    """Bind one observed instance and the remote service creation identity."""
    record_owned_instance(ownership, instance_id)
    capture_owned_service_identity(ownership, token)


def sdk_arguments(address, namespace):
    arguments = ["--address", address, "--namespace", namespace, "--timeout", "5000"]
    if os.getenv("POLARIS_DEMO_OFFLINE") != "1" and (configured := os.getenv("POLARIS_E2E_CONFIG")):
        arguments += ["--config", configured]
    return arguments


async def real_skill_reference(address, namespace, *, entry, service_name=""):
    """Resolve the published Skill selected for a real E2E scenario."""
    configured = os.getenv("POLARIS_SKILL_NAME", "").strip()
    if configured:
        return configured, os.getenv("POLARIS_SKILL_VERSION", "").strip()
    args = _common.parser("Skill probe").parse_args(sdk_arguments(address, namespace))
    sdk = _common.context(args, entry=entry, component="skill-probe")
    try:
        if service_name:
            async with PolarisSkillLoader(
                sdk,
                namespace,
                service_name=service_name,
            ) as loader:
                skills = await loader.list_skills()
            if not skills:
                raise AssertionError(f"No mounted Skill is available on {namespace}/{service_name}")
            return skills[0].name, ""
        response = await SkillAPI(sdk).async_list_skills(
            SkillListRequest(
                namespace=namespace,
                offset=0,
                limit=50,
                timeout=5000,
            )
        )
    finally:
        await asyncio.to_thread(sdk.destroy)
    resources = [item for item in (response.resources or ()) if item.name.strip()]
    if not resources:
        raise AssertionError(f"No published Skill is available in {namespace}")
    selected = resources[0]
    version = selected.version_info.active_version if selected.version_info is not None else ""
    return selected.name, version


async def real_skill_resource(address, namespace, *, entry):
    """Return the published Skill metadata needed to mount one resource."""
    configured = os.getenv("POLARIS_SKILL_NAME", "").strip()
    args = _common.parser("Skill mount probe").parse_args(sdk_arguments(address, namespace))
    sdk = _common.context(args, entry=entry, component="skill-mount-probe")
    try:
        response = await SkillAPI(sdk).async_list_skills(
            SkillListRequest(
                namespace=namespace,
                name=configured,
                offset=0,
                limit=50,
                timeout=5000,
            )
        )
    finally:
        await asyncio.to_thread(sdk.destroy)
    resources = [item for item in (response.resources or ()) if item.name.strip()]
    if configured:
        resources = [item for item in resources if item.name == configured]
    if not resources:
        raise AssertionError(f"No published Skill is available in {namespace}")
    selected = resources[0]
    version = os.getenv("POLARIS_SKILL_VERSION", "").strip()
    if not version and selected.version_info is not None:
        version = selected.version_info.active_version
    if not version:
        raise AssertionError(f"Published Skill {selected.name} has no active version")
    return selected, version


def skill_mount(resource, version):
    """Build one service-level Skill mount from published resource metadata."""
    return {
        "id": str(resource.id),
        "name": f"{resource.namespace}:{resource.name}",
        "description": resource.description,
        "version": version,
    }


def assert_ai_logs(*categories):
    run = Path(os.environ["POLARIS_DEMO_RUN_DIR"])
    root = run / "polaris" / "log" / "ai"
    files = {}
    for category in categories:
        category_files = sorted(
            path for path in (root / category).glob("polaris-ai-*.log") if path.is_file()
        )
        assert category_files, f"No AI {category} log under {root}"
        files[category] = [str(path.relative_to(run)) for path in category_files]
    return files


async def eventually(callback, *, timeout=20, task=None):
    deadline = asyncio.get_running_loop().time() + timeout
    last_error = None
    while asyncio.get_running_loop().time() < deadline:
        if task is not None and task.done():
            await task
            raise AssertionError("Provider exited before verification completed")
        try:
            result = await callback()
            if result:
                return result
        except SDKError as error:
            last_error = error
        await asyncio.sleep(0.2)
    raise AssertionError(f"Timed out waiting for verification condition: {last_error}")


def assert_instance_agent_card(instance, name, host, *, registration_port=1):
    """Assert the instance-level AgentCard registration contract."""
    assert instance.get_host() == host
    assert instance.get_port() == registration_port
    assert instance.get_protocol() == ""
    metadata = instance.get_metadata()
    required_keys = {
        "ai-agent-name",
        "ai-agent-card",
        "ai-a2a-version",
    }
    # Discovery expands server-side location/version fields into metadata.
    assert required_keys <= set(metadata)
    assert not {"a2a.agent.card", "a2a.transport", "a2a.path"} & set(metadata)
    card_payload = json.loads(metadata["ai-agent-card"])
    assert card_payload["name"] == name
    assert instance.get_version() == card_payload["version"]
    assert metadata["ai-a2a-version"] == "1.0"
    interfaces = card_payload["supportedInterfaces"]
    assert interfaces and all(urlsplit(item["url"]).hostname == host for item in interfaces)
    return card_payload, interfaces


def retain_requested():
    return os.getenv(RETAIN_ENV, "").lower() in ("1", "true", "yes", "on")


async def hold_for_cleanup(label="provider"):
    """Keep this verifier alive with its in-process servers until cleanup signals it."""
    if not retain_requested():
        return
    case_dir = Path(os.environ["POLARIS_DEMO_DIRECTORY"])
    record_external_process(case_dir, psutil.Process(), __file__)
    ready_path = os.getenv("POLARIS_E2E_RETAIN_READY_FILE", "").strip()
    if ready_path:
        path = Path(ready_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(
            json.dumps({"pid": os.getpid(), "label": label, "ready": True}) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)
    print(
        f"Retained {label} process {os.getpid()}; run cleanup to stop it",
        flush=True,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop.set)
        except (NotImplementedError, RuntimeError):
            signal.signal(signum, lambda *_args: loop.call_soon_threadsafe(stop.set))
    await stop.wait()


def start_retained_provider(
    arguments,
    *,
    service_token="",
    entry=None,
    log_name="provider.log",
):
    entry = Path(entry) if entry is not None else (
        REPO / "examples/agentscope/a2a/provider/main.py"
    )
    run_dir = Path(os.environ["POLARIS_DEMO_RUN_DIR"])
    case_dir = Path(os.environ["POLARIS_DEMO_DIRECTORY"])
    work_dir = run_dir / "work"
    log_path = run_dir / log_name
    process_options = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    output = log_path.open("w", encoding="utf-8")
    env = os.environ.copy()
    env["POLARIS_SERVICE_TOKEN"] = service_token
    try:
        process = subprocess.Popen(
            [sys.executable, str(entry), *arguments],
            cwd=work_dir,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
            text=True,
            **process_options,
        )
    finally:
        output.close()
    try:
        record = record_external_process(case_dir, psutil.Process(process.pid), entry)
    except BaseException:
        stop_retained_provider(process, None)
        raise
    return process, record, log_path


async def wait_for_registered_instance(
    address,
    namespace,
    service,
    *,
    token="",
    exclude_ids=(),
    process=None,
    timeout=30,
):
    args = sdk_arguments(address, namespace)
    probe = _common.context(
        _common.parser("Retained instance probe").parse_args(args),
        component="retained-instance-probe",
    )
    try:
        consumer = ConsumerAPI(probe)
        request = GetAllInstancesRequest(namespace=namespace, service=service, timeout=1000)
        excluded = set(exclude_ids)

        async def registered():
            if process is not None and process.poll() is not None:
                raise AssertionError(
                    f"Retained provider exited with code {process.returncode}",
                )
            snapshot = await consumer.async_get_all_instances(request)
            return next(
                (
                    item for item in snapshot.get_instances()
                    if item.get_id() not in excluded
                    and item.is_healthy()
                    and not item.is_isolated()
                ),
                None,
            )

        return await eventually(registered, timeout=timeout)
    finally:
        await asyncio.to_thread(probe.destroy)


def stop_retained_provider(process, record):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    if record is not None:
        record.unlink(missing_ok=True)


async def call_card_interface(card_payload, binding, protocol_version, message):
    card = decode_card(json.dumps(card_payload) if isinstance(card_payload, dict) else card_payload)
    interface = next(
        (
            item
            for item in card.supported_interfaces
            if item.protocol_binding == binding and item.protocol_version == protocol_version
        ),
        None,
    )
    assert interface is not None, f"Missing {binding} {protocol_version} interface"
    selected = AgentCard()
    selected.CopyFrom(card)
    del selected.supported_interfaces[:]
    selected.supported_interfaces.append(interface)
    async with httpx.AsyncClient(timeout=10, trust_env=False) as http_client:
        client = ClientFactory(
            ClientConfig(
                streaming=True,
                polling=False,
                httpx_client=http_client,
                supported_protocol_bindings=[binding],
            )
        ).create(selected)
        async with A2AAgent(selected, client=client) as agent:
            reply = await agent.reply(UserMsg(name="user", content=message))
            return reply.get_text_content()


async def verify_retained_a2a(address, namespace, token):
    name = service_name("a2a-multi-protocol")
    host = get_local_host(address)
    args = sdk_arguments(address, namespace)
    ownership = own_service(address, namespace, name)
    provider, record, log_path = start_retained_provider(
        [
            *args,
            "--service",
            name,
            "--host",
            host,
            "--port",
            "0",
            "--ttl",
            "1",
            "--agent-version",
            "2.1.0",
            "--multi-protocol",
        ],
        service_token=token,
    )
    probe = None
    try:
        probe = _common.context(
            _common.parser("Retained A2A probe").parse_args(args),
            component="retained-probe",
        )
        consumer = ConsumerAPI(probe)
        request = GetAllInstancesRequest(namespace=namespace, service=name, timeout=1000)

        async def registered():
            if provider.poll() is not None:
                raise AssertionError(
                    f"Retained provider exited with code {provider.returncode}; log={log_path}"
                )
            snapshot = await consumer.async_get_all_instances(request)
            return next(
                (
                    instance
                    for instance in snapshot.get_instances()
                    if instance.is_healthy() and not instance.is_isolated()
                ),
                None,
            )

        instance = await eventually(registered, timeout=30)
        record_ownership(ownership, instance.get_id(), token)
        card_payload, interfaces = assert_instance_agent_card(instance, name, host)
        assert instance.get_version() == "2.1.0"
        assert len(interfaces) == 3
        declared = {
            (item["protocolBinding"], item["protocolVersion"], item.get("tenant", ""))
            for item in interfaces
        }
        assert declared == {
            ("JSONRPC", "1.0", name),
            ("JSONRPC", "0.3", ""),
            ("HTTP+JSON", "1.0", ""),
        }
        replies = [
            await call_card_interface(card_payload, "JSONRPC", "1.0", "jsonrpc-1.0"),
            await call_card_interface(card_payload, "JSONRPC", "0.3", "jsonrpc-0.3"),
            await call_card_interface(card_payload, "HTTP+JSON", "1.0", "http-json-1.0"),
        ]
        assert replies == [
            "Echo: jsonrpc-1.0",
            "Echo: jsonrpc-0.3",
            "Echo: http-json-1.0",
        ]
        await asyncio.sleep(3.2)
        assert await registered(), "Retained provider disappeared while heartbeats ran"
    except BaseException:
        stop_retained_provider(provider, record)
        raise
    finally:
        if probe is not None:
            await asyncio.to_thread(probe.destroy)
    return {
        "service": name,
        "instance_id": instance.get_id(),
        "interfaces": interfaces,
        "replies": replies,
        "retained": True,
        "pid": provider.pid,
        "process_record": str(record),
        "provider_log": str(log_path),
    }


async def verify_a2a(
    address,
    namespace,
    token,
    stub,
    *,
    provider_arguments=(),
    service_kind="a2a",
    messages=("Hello Polaris",),
    expected_reply="Echo: Hello Polaris",
):
    name = service_name(service_kind) if stub is None else "offline-echo-agent"
    host = registration_host(address, stub)
    args = sdk_arguments(address, namespace)
    ownership = own_service(address, namespace, name) if stub is None else None
    initial_counts = (
        (stub.count("register"), stub.count("deregister")) if stub is not None else (0, 0)
    )
    provider = asyncio.create_task(
        provider_demo.main(
            [
                *args,
                "--service",
                name,
                "--service-token",
                token,
                "--host",
                host,
                "--port",
                "0",
                "--ttl",
                "1",
                "--multi-interface",
                *provider_arguments,
            ]
        )
    )
    probe = None
    instance_id = None
    try:
        probe = _common.context(_common.parser("Probe").parse_args(args), component="probe")
        consumer = ConsumerAPI(probe)
        request = GetAllInstancesRequest(namespace=namespace, service=name, timeout=1000)

        async def registered():
            snapshot = await consumer.async_get_all_instances(request)
            return next(
                (
                    i
                    for i in snapshot.get_instances()
                    if i.get_metadata().get("ai-agent-name") == name
                    and i.is_healthy()
                    and not i.is_isolated()
                ),
                None,
            )

        instance = await eventually(registered, task=provider)
        instance_id = instance.get_id()
        assert instance_id
        if ownership is not None:
            record_ownership(ownership, instance_id, token)
        _, interfaces = assert_instance_agent_card(instance, name, host)
        assert len(interfaces) >= 2
        assert {"JSONRPC", "HTTP+JSON"} <= {item["protocolBinding"] for item in interfaces}
        registration_port = instance.get_port()
        business_port = urlsplit(interfaces[0]["url"]).port
        assert business_port and business_port != registration_port
        consumer_arguments = [*args, "--service", name]
        for message in messages:
            consumer_arguments += ["--message", message]
        reply = await consumer_demo.main(consumer_arguments)
        if expected_reply is not None:
            assert reply == expected_reply
        if stub is not None:

            async def heartbeat_seen():
                return stub.count("heartbeat") > 0

            await eventually(heartbeat_seen, timeout=5, task=provider)
        else:
            await asyncio.sleep(3.2)
            assert await registered(), "TTL 1 provider disappeared while automatic heartbeats ran"
        await hold_for_cleanup("A2A provider")
    finally:
        provider.cancel()
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await provider
            if probe is not None and instance_id is not None:

                async def deregistered():
                    snapshot = await ConsumerAPI(probe).async_get_all_instances(
                        GetAllInstancesRequest(namespace=namespace, service=name, timeout=1000),
                    )
                    return all(i.get_id() != instance_id for i in snapshot.get_instances())

                await eventually(deregistered)
        finally:
            if probe is not None:
                await asyncio.to_thread(probe.destroy)
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family) as reserved:
        reserved.bind((host, 0))
        control_port = reserved.getsockname()[1]
    with socket.socket(family) as control:
        control.settimeout(1)
        port_probe_available = control.connect_ex((host, control_port)) != 0
    if port_probe_available:
        with socket.socket(family) as client:
            client.settimeout(1)
            assert client.connect_ex((host, business_port)) != 0, (
                "A2A listener remained open after shutdown"
            )
    if stub is not None:
        assert (
            stub.count("register") - initial_counts[0] == 1
            and stub.count("deregister") - initial_counts[1] == 1
        )
        assert not stub.instances
        heartbeats = stub.count("heartbeat")
        await asyncio.sleep(1.2)
        assert stub.count("heartbeat") == heartbeats, "Heartbeat continued after deregistration"
    return {
        "service": name,
        "instance_id": instance_id,
        "host": host,
        "registration_port": registration_port,
        "business_port": business_port,
        "reply": reply,
        "deregistered": True,
    }


@contextlib.asynccontextmanager
async def auto_discovery_providers(address, namespace, token, stub, providers_by_service):
    """Start registered Providers and wait for their shared directory to be ready."""
    host = registration_host(address, stub)
    args = sdk_arguments(address, namespace)
    ownership = (
        {service: own_service(address, namespace, service) for service in providers_by_service}
        if stub is None else {}
    )
    providers = []
    probe = None
    try:
        for service, start in providers_by_service.items():
            providers.append(asyncio.create_task(start([
                *args, "--service", service, "--service-token", token if ownership else "",
                "--host", host, "--port", "0", "--ttl", "1",
            ])))
        probe = _common.context(
            _common.parser("Auto discovery probe").parse_args(args),
            component="auto-discovery-probe",
        )
        probe_api = AgentDiscoveryAPI(probe)

        async def registered():
            for task in providers:
                if task.done():
                    await task
                    raise AssertionError("Auto discovery provider exited before readiness")
            snapshot = await probe_api.async_get_agent_services(
                GetAgentServicesRequest(namespace),
            )
            names = {item.name for item in snapshot.services}
            return providers_by_service.keys() <= names

        await eventually(registered, timeout=30)
        for service, record in ownership.items():
            instances = await probe_api.async_discover_agent_instances(
                DiscoverAgentInstancesRequest(namespace, service),
            )
            ids = [
                node.get_id()
                for node in instances.get_instances()
                if node.is_healthy() and not node.is_isolated()
            ]
            assert ids, f"no healthy instance found for {service}"
            record_ownership(record, ids[0], token)
        yield args, probe_api
    finally:
        for task in providers:
            task.cancel()
        try:
            if providers:
                results = await asyncio.gather(*providers, return_exceptions=True)
                for item in results:
                    if isinstance(item, BaseException) and not isinstance(
                        item, asyncio.CancelledError,
                    ):
                        raise item
        finally:
            if probe is not None:
                await asyncio.to_thread(probe.destroy)


async def verify_auto_discovery(address, namespace, token, stub):
    """Search the AI Agent catalog and delegate to a downstream Agent."""
    if stub is not None:
        billing, order = "billing-refunds", "order-status"
        discovery_message = "help me refund order 123"
    else:
        run_tag = uuid.uuid4().hex[:12]
        billing = service_name(f"billing-refunds-auto-{run_tag}")
        order = service_name(f"order-status-auto-{run_tag}")
        discovery_message = f"help me refund order 123 {run_tag}"
    providers = {service: auto_discovery_provider.main for service in (billing, order)}
    reply = static_reply = fallback_reply = ""
    async with auto_discovery_providers(address, namespace, token, stub, providers) as (
        args, probe_api,
    ):

        if stub is not None:
            controller = PolarisAutoDiscovery(
                probe_api,
                namespace,
                self_service="coordinator",
                protocol_binding="JSONRPC",
            )
            try:
                run = controller.new_run(
                    "help me refund order 123",
                    chain=new_chain_context("integration-chain"),
                    credential="probe-credential",
                )
                found = await controller.discover(run, "billing refunds", 5)
                assert found.candidates and found.candidates[0].service == billing
                first_id = found.candidates[0].candidate_id
                instance_before = len(stub.discover_requests(1))
                second = await controller.discover(run, "billing refunds", 5)
                assert second.candidates and second.candidates[0].candidate_id != first_id
                stale = await controller.invoke(run, first_id, "refund order")
                assert stale.status == "candidate_expired"
                assert len(stub.discover_requests(1)) == instance_before
                limited_run = controller.new_run(
                    "help me refund order 123",
                    chain=A2AChainContext("integration-chain-limit", 3, 3),
                    credential="probe-credential",
                )
                limited_found = await controller.discover(
                    limited_run, "billing refunds", 5,
                )
                assert limited_found.candidates
                limited = await controller.invoke(
                    limited_run, limited_found.candidates[0].candidate_id, "refund order",
                )
                assert limited.status == "hop_limit_exceeded"
                assert len(stub.discover_requests(1)) == instance_before
                controller.close_run(run)
                controller.close_run(limited_run)
            finally:
                controller.close()
        await asyncio.to_thread(probe_api.context.destroy)

        async def run_coordinator(extra, message):
            return await auto_discovery_coordinator.main([
                *args, "--message", message, *extra,
            ])

        instance_before = len(stub.discover_requests(1)) if stub is not None else 0
        reply = await run_coordinator((), discovery_message)
        assert reply == f"completed: {billing}: {discovery_message}", reply
        if stub is not None:
            assert stub.discover_requests(6)
            new_instances = stub.discover_requests(1)[instance_before:]
            assert len(new_instances) == 1
            assert new_instances[0].service.name.value == billing
            assert new_instances[0].service.revision.value == ""

        catalog_before = len(stub.discover_requests(6)) if stub is not None else 0
        instance_before = len(stub.discover_requests(1)) if stub is not None else 0
        static_reply = await run_coordinator(
            ("--static-service", "static"), "static refund routing",
        )
        assert static_reply == "static: static refund routing", static_reply
        if stub is not None:
            assert len(stub.discover_requests(6)) == catalog_before
            assert len(stub.discover_requests(1)) == instance_before

        if stub is not None:
            for backup_root in (
                Path(os.environ["POLARIS_DEMO_RUN_DIR"]) / "polaris" / "backup",
                Path.cwd() / "polaris" / "backup",
            ):
                for backup in backup_root.rglob("*#agent_services.json"):
                    backup.unlink(missing_ok=True)
            instance_before = len(stub.discover_requests(1))
            stub.fail_catalog = True
            try:
                fallback_reply = await run_coordinator(
                    ("--fallback-service", billing), "fallback refund task",
                )
            finally:
                stub.fail_catalog = False
            assert fallback_reply == f"fallback: {billing}: fallback refund task", fallback_reply
            new_instances = stub.discover_requests(1)[instance_before:]
            assert len(new_instances) == 1
            assert new_instances[0].service.name.value == billing

            stub.hide_agent(billing)
            try:
                hidden_reply = await run_coordinator((), "help me refund order 123")
            finally:
                with stub.lock:
                    stub.hidden_agents.discard(billing)
                    stub.revision += 1
            assert hidden_reply == f"completed: {order}: help me refund order 123", hidden_reply
        await hold_for_cleanup("AgentScope A2A providers")
    if stub is not None:
        assert not stub.instances
    return {
        "services": [billing, order],
        "reply": reply,
        "static_reply": static_reply,
        "fallback_reply": fallback_reply,
        "deregistered": True,
    }


async def verify_langgraph_auto_discovery(address, namespace, token, stub):
    coordinator = importlib.import_module(
        "examples.langgraph.a2a-auto-discovery.coordinator.main",
    )
    graph_provider = importlib.import_module("examples.langgraph.a2a-auto-discovery.provider.main")
    suffix = f"-lg-{uuid.uuid4().hex[:12]}" if stub is None else ""
    billing, order = f"billing-refunds{suffix}", f"order-status{suffix}"
    task = f"get help with {billing} and {order}"
    providers = {billing: auto_discovery_provider.main, order: graph_provider.main}
    requests = []
    candidates = []

    def record_request(service, app):
        async def wrapped(scope, receive, send):
            if scope["type"] == "http":
                headers = dict(scope["headers"])
                requests.append((
                    service, scope["method"], headers.get(b"x-polaris-agent-hop-count"),
                ))
            await app(scope, receive, send)
        return wrapped

    def record_provider(build):
        def build_recording_server(service, *args, **kwargs):
            app, card = build(service, *args, **kwargs)
            return record_request(service, app), card
        return build_recording_server

    with (
        patch.object(auto_discovery_provider, "create_server",
                     record_provider(auto_discovery_provider.create_server)),
        patch.object(graph_provider, "create_server", record_provider(graph_provider.create_server)),
    ):
        async with auto_discovery_providers(address, namespace, token, stub, providers) as (
            args, probe_api,
        ):
            await asyncio.to_thread(probe_api.context.destroy)
            model = coordinator.DiscoveryDemoModel(
                preferred_service=billing, observe_candidates=candidates.append,
            )
            catalog_before = len(stub.discover_requests(6)) if stub is not None else 0
            instances_before = len(stub.discover_requests(1)) if stub is not None else 0
            static_reply = await coordinator.main([
                *args, "--enable-auto-discovery", "--static-service", order, "--message", task,
            ], model=model)
            assert static_reply == f"static: {order}: {task}", static_reply
            assert candidates == [] and requests == [(order, "POST", b"1")]
            if stub is not None:
                assert len(stub.discover_requests(6)) == catalog_before
                assert {item.service.name.value
                        for item in stub.discover_requests(1)[instances_before:]} == {order}

            instances_before = len(stub.discover_requests(1)) if stub is not None else 0
            with patch.dict(os.environ, {"POLARIS_AI_LANGGRAPH_A2A_AUTO_DISCOVERY_ENABLED": "false"}):
                disabled_reply = await coordinator.main([*args, "--message", task], model=model)
            assert disabled_reply == f"local: {task}", disabled_reply
            assert candidates == [] and requests == [(order, "POST", b"1")]
            if stub is not None:
                assert len(stub.discover_requests(6)) == catalog_before
                assert len(stub.discover_requests(1)) == instances_before

            async def delegate():
                return await coordinator.main([
                    *args, "--enable-auto-discovery", "--message", task,
                ], model=model)

            reply = await delegate()
            assert reply == f"completed: {billing}: {task}", reply
            assert len(candidates) == 1 and {billing, order} <= set(candidates[0])
            assert requests == [(order, "POST", b"1"), (billing, "POST", b"1")]
            if stub is not None:
                assert len(stub.discover_requests(6)) > catalog_before
                instance_requests = stub.discover_requests(1)[instances_before:]
                assert len(instance_requests) == 1
                assert instance_requests[0].service.name.value == billing
                assert instance_requests[0].service.revision.value == ""

            # Select the LangGraph Provider through the same dynamic tool path.
            model.preferred_service = order
            graph_reply = await delegate()
            assert graph_reply == f"completed: {order}: {task}", graph_reply
            assert requests == [(order, "POST", b"1"), (billing, "POST", b"1"), (order, "POST", b"1")]
            reverse_task = f"get help with {order}"
            reverse_reply = await auto_discovery_coordinator.main([
                *args, "--message", reverse_task,
            ])
            assert reverse_reply == f"completed: {order}: {reverse_task}", reverse_reply
            assert requests[3:] == [(order, "POST", b"1")]
        await hold_for_cleanup("LangGraph A2A providers")
    if stub is not None:
        assert not stub.instances
    return {
        "services": [billing, order],
        "candidates": candidates,
        "reply": reply,
        "langgraph_provider_reply": graph_reply,
        "agentscope_coordinator_reply": reverse_reply,
        "static_reply": static_reply,
        "disabled_reply": disabled_reply,
        "requests": [{"service": service, "method": method, "hop": int(hop)}
                     for service, method, hop in requests],
        "deregistered": True,
    }


async def verify_langgraph_a2a(address, namespace, token, stub):
    """Verify a LangGraph A2A Provider and a LangGraph known-service Consumer."""
    provider_module = importlib.import_module("examples.langgraph.a2a.provider.main")
    consumer_module = importlib.import_module("examples.langgraph.a2a.consumer.main")
    name = (
        f"langgraph-a2a-{uuid.uuid4().hex[:12]}"
        if stub is None else "offline-langgraph-a2a"
    )
    host = registration_host(address, stub)
    args = sdk_arguments(address, namespace)
    ownership = own_service(address, namespace, name) if stub is None else None
    counts = (stub.count("register"), stub.count("deregister")) if stub is not None else (0, 0)
    provider = asyncio.create_task(
        provider_module.main([
            *args,
            "--service", name,
            "--host", host,
            "--port", "0",
            "--ttl", "1",
            "--service-token", token,
        ])
    )
    probe = None
    instance_id = None
    try:
        probe = _common.context(
            _common.parser("LangGraph A2A probe").parse_args(args),
            component="langgraph-a2a-probe",
        )
        consumer = ConsumerAPI(probe)
        request = GetAllInstancesRequest(namespace=namespace, service=name, timeout=1000)

        async def registered():
            snapshot = await consumer.async_get_all_instances(request)
            return next(
                (
                    item
                    for item in snapshot.get_instances()
                    if item.get_metadata().get("ai-agent-name") == name
                    and item.is_healthy()
                    and not item.is_isolated()
                ),
                None,
            )

        instance = await eventually(registered, task=provider)
        instance_id = instance.get_id()
        if ownership is not None:
            record_ownership(ownership, instance_id, token)
        _, interfaces = assert_instance_agent_card(instance, name, host)
        assert len(interfaces) == 1
        assert interfaces[0]["protocolBinding"] == "JSONRPC"
        reply = await consumer_module.main([
            *args,
            "--service", name,
            "--message", "Hello LangGraph",
        ])
        assert reply == f"{name}: Hello LangGraph", reply
        if stub is not None:
            async def heartbeat_seen():
                return stub.count("heartbeat") > 0

            await eventually(heartbeat_seen, timeout=5, task=provider)
        await hold_for_cleanup("LangGraph A2A provider")
    finally:
        provider.cancel()
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await provider
            if probe is not None and instance_id is not None:
                async def deregistered():
                    snapshot = await ConsumerAPI(probe).async_get_all_instances(request)
                    return all(item.get_id() != instance_id for item in snapshot.get_instances())

                await eventually(deregistered)
        finally:
            if probe is not None:
                await asyncio.to_thread(probe.destroy)
    if stub is not None:
        assert stub.count("register") - counts[0] == 1
        assert stub.count("deregister") - counts[1] == 1
        assert not stub.instances
    return {
        "service": name,
        "instance_id": instance_id,
        "host": host,
        "protocol_binding": "JSONRPC",
        "reply": reply,
        "deregistered": True,
    }


async def verify_langgraph_remote_graph(address, namespace, token, stub):
    """Verify LangGraph registration, Polaris resolution and native RemoteGraph call."""
    provider_module = importlib.import_module("examples.langgraph.remote_graph.provider.main")
    consumer_module = importlib.import_module("examples.langgraph.remote_graph.consumer.main")
    name = (
        f"langgraph-remote-{uuid.uuid4().hex[:12]}"
        if stub is None else "offline-langgraph-remote"
    )
    graph_id = "echo-graph"
    host = registration_host(address, stub)
    args = sdk_arguments(address, namespace)
    ownership = own_service(address, namespace, name) if stub is None else None
    counts = (stub.count("register"), stub.count("deregister")) if stub is not None else (0, 0)
    provider = asyncio.create_task(
        provider_module.main([
            *args,
            "--service", name,
            "--graph-id", graph_id,
            "--host", host,
            "--port", "0",
            "--ttl", "1",
            "--service-token", token,
        ])
    )
    probe = None
    instance_id = None
    try:
        probe = _common.context(
            _common.parser("LangGraph RemoteGraph probe").parse_args(args),
            component="langgraph-remote-probe",
        )
        consumer = ConsumerAPI(probe)
        request = GetAllInstancesRequest(namespace=namespace, service=name, timeout=1000)

        async def registered():
            snapshot = await consumer.async_get_all_instances(request)
            return next(
                (
                    item
                    for item in snapshot.get_instances()
                    if item.get_metadata().get("langgraph.graph-id") == graph_id
                    and item.is_healthy()
                    and not item.is_isolated()
                ),
                None,
            )

        instance = await eventually(registered, task=provider)
        instance_id = instance.get_id()
        if ownership is not None:
            record_ownership(ownership, instance_id, token)
        assert instance.get_host() == host
        assert instance.get_port() > 0
        assert instance.get_protocol() == "http"
        assert instance.get_version() == "1.0.0"
        metadata = instance.get_metadata()
        assert metadata.get("ai-agent-name") == name
        assert {"ai-agent-card", "ai-a2a-version"}.isdisjoint(metadata)
        assert {
            key: metadata.get(key)
            for key in ("langgraph.graph-id", "langgraph.path", "langgraph.protocol")
        } == {
            "langgraph.graph-id": graph_id,
            "langgraph.path": "/",
            "langgraph.protocol": "http",
        }
        reply = await consumer_module.main([
            *args,
            "--service", name,
            "--graph-id", graph_id,
            "--message", "Hello RemoteGraph",
        ])
        assert reply == f"{name}: Hello RemoteGraph", reply
        if stub is not None:
            async def heartbeat_seen():
                return stub.count("heartbeat") > 0

            await eventually(heartbeat_seen, timeout=5, task=provider)
        await hold_for_cleanup("LangGraph RemoteGraph provider")
    finally:
        provider.cancel()
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await provider
            if probe is not None and instance_id is not None:
                async def deregistered():
                    snapshot = await ConsumerAPI(probe).async_get_all_instances(request)
                    return all(item.get_id() != instance_id for item in snapshot.get_instances())

                await eventually(deregistered)
        finally:
            if probe is not None:
                await asyncio.to_thread(probe.destroy)
    if stub is not None:
        assert stub.count("register") - counts[0] == 1
        assert stub.count("deregister") - counts[1] == 1
        assert not stub.instances
    return {
        "service": name,
        "graph_id": graph_id,
        "instance_id": instance_id,
        "host": host,
        "reply": reply,
        "deregistered": True,
    }


async def verify_streaming_provider(address, namespace, token, stub):
    name = service_name("a2a-streaming")
    host = registration_host(address, stub)
    args = sdk_arguments(address, namespace)
    ownership = own_service(address, namespace, name) if stub is None else None
    provider = asyncio.create_task(
        streaming_provider_demo.main(
            [
                *args,
                "--service",
                name,
                "--service-token",
                token,
                "--host",
                host,
                "--port",
                "0",
                "--ttl",
                "1",
            ]
        )
    )
    probe = None
    instance_id = None
    try:
        probe = _common.context(
            _common.parser("Streaming probe").parse_args(args),
            component="streaming-probe",
        )
        consumer = ConsumerAPI(probe)

        async def registered():
            snapshot = await consumer.async_get_all_instances(
                GetAllInstancesRequest(
                    namespace=namespace,
                    service=name,
                    timeout=1000,
                )
            )
            return next(
                (
                    instance
                    for instance in snapshot.get_instances()
                    if instance.is_healthy() and not instance.is_isolated()
                ),
                None,
            )

        instance = await eventually(registered, task=provider)
        instance_id = instance.get_id()
        assert instance_id
        if ownership is not None:
            record_ownership(ownership, instance_id, token)
        assert_instance_agent_card(instance, name, host)
        replies = await console_consumer_demo.main(
            [
                *args,
                "--service",
                name,
                "--message",
                "weather in Shanghai",
                "--message",
                "12 + 30",
            ]
        )
        assert isinstance(replies, list) and len(replies) == 2
        assert "Sunny" in replies[0] and "Shanghai" in replies[0]
        assert "42" in replies[1]
        await hold_for_cleanup("streaming A2A provider")
    finally:
        provider.cancel()
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await provider
            if probe is not None and instance_id is not None:
                consumer = ConsumerAPI(probe)

                async def deregistered():
                    snapshot = await consumer.async_get_all_instances(
                        GetAllInstancesRequest(
                            namespace=namespace,
                            service=name,
                            timeout=1000,
                        )
                    )
                    return all(
                        instance.get_id() != instance_id for instance in snapshot.get_instances()
                    )

                await eventually(deregistered)
        finally:
            if probe is not None:
                await asyncio.to_thread(probe.destroy)
    return {
        "service": name,
        "instance_id": instance_id,
        "replies": replies,
        "streamed_tools": True,
        "deregistered": True,
    }


async def verify_state_resume(address, namespace, token, stub):
    name = service_name("a2a-state-resume")
    host = registration_host(address, stub)
    args = sdk_arguments(address, namespace)
    ownership = own_service(address, namespace, name) if stub is None else None
    provider = asyncio.create_task(
        streaming_provider_demo.main(
            [
                *args,
                "--service",
                name,
                "--service-token",
                token,
                "--host",
                host,
                "--port",
                "0",
                "--ttl",
                "1",
            ]
        )
    )
    probe = None
    instance_id = None
    state_file = Path.cwd() / "a2a-state.json"
    try:
        probe = _common.context(
            _common.parser("State probe").parse_args(args),
            component="state-probe",
        )
        consumer = ConsumerAPI(probe)

        async def registered():
            snapshot = await consumer.async_get_all_instances(
                GetAllInstancesRequest(
                    namespace=namespace,
                    service=name,
                    timeout=1000,
                )
            )
            return next(
                (
                    instance
                    for instance in snapshot.get_instances()
                    if instance.is_healthy() and not instance.is_isolated()
                ),
                None,
            )

        instance = await eventually(registered, task=provider)
        instance_id = instance.get_id()
        assert instance.get_host() == host
        if ownership is not None:
            record_ownership(ownership, instance_id, token)
        common = [
            *args,
            "--service",
            name,
            "--state-file",
            str(state_file),
        ]
        first = await state_resume_demo.main(
            [
                *common,
                "--message",
                "remember first turn",
            ]
        )
        second = await state_resume_demo.main(
            [
                *common,
                "--message",
                "continue same context",
            ]
        )
        assert first["context_id"]
        assert first["context_id"] == second["context_id"]
        assert "first turn" in first["replies"][0]
        assert "same context" in second["replies"][0]
        assert state_file.is_file()
        await hold_for_cleanup("state-resume A2A provider")
    finally:
        provider.cancel()
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await provider
            if probe is not None and instance_id is not None:
                consumer = ConsumerAPI(probe)

                async def deregistered():
                    snapshot = await consumer.async_get_all_instances(
                        GetAllInstancesRequest(
                            namespace=namespace,
                            service=name,
                            timeout=1000,
                        )
                    )
                    return all(
                        instance.get_id() != instance_id for instance in snapshot.get_instances()
                    )

                await eventually(deregistered)
        finally:
            if probe is not None:
                await asyncio.to_thread(probe.destroy)
    return {
        "service": name,
        "context_id": first["context_id"],
        "task_id": second["task_id"],
        "turns": 2,
        "resumed": True,
    }


async def verify_skill_a2a(address, namespace, token, stub):
    mounted_service = os.getenv("POLARIS_AGENT_SERVICE", "") if stub is None else ""
    if stub is None:
        skill_name, discovered_version = await real_skill_reference(
            address,
            namespace,
            entry=__file__,
            service_name=mounted_service,
        )
        skill_version = os.getenv("POLARIS_SKILL_VERSION", "") or discovered_version
    else:
        skill_name, skill_version = "weather", ""

    async def verify_source(source, service=""):
        provider_arguments = [
            "--skill-source",
            source,
            "--skill-version",
            skill_version,
        ]
        if source == "published":
            provider_arguments += ["--skill-name", skill_name]
        if source == "mounted":
            provider_arguments += ["--skill-service", service]
        result = await verify_a2a(
            address,
            namespace,
            token,
            stub,
            provider_arguments=provider_arguments,
            service_kind="a2a-skill",
            messages=("/skill-list", f"/skill {skill_name}"),
            expected_reply=None,
        )
        replies = result["reply"]
        assert isinstance(replies, list) and len(replies) == 2
        assert replies[0] == skill_name
        assert replies[1].startswith(f"{skill_name}\n\n")
        return result

    if stub is None:
        source = "mounted" if mounted_service else "published"
        result = await verify_source(source, mounted_service)
        result["skill_source"] = source
        result["skill_name"] = skill_name
        return result

    published = await verify_source("published")
    stub.mounted_services = {"offline-echo-agent"}
    await verify_source("mounted", "offline-echo-agent")
    published["skill_sources"] = ["published", "mounted"]
    published["skill_name"] = skill_name
    return published


async def _verify_dynamic_skill_agent(
    address,
    namespace,
    token,
    stub,
    *,
    framework,
    name,
    provider_runner,
    provider_arguments=(),
    label,
):
    """Start an empty mounted Agent service, then mount a Skill without restarting."""
    host = registration_host(address, stub)
    args = sdk_arguments(address, namespace)
    ownership = own_service(address, namespace, name) if stub is None else None
    if stub is None:
        resource, skill_version = await real_skill_resource(
            address,
            namespace,
            entry=__file__,
        )
        skill_name = resource.name
        mount = skill_mount(resource, skill_version)
    else:
        skill_name, skill_version = "weather", "mounted-v2"
        mount = {
            "id": "offline-weather",
            "name": f"{namespace}:{skill_name}",
            "description": "weather integration fixture",
            "version": skill_version,
        }
        with stub.lock:
            stub.mounted_services.discard(name)
            stub.revision += 1
    if stub is None:
        ensure_ai_agent_service(address, namespace, name, token)
        capture_owned_service_identity(ownership, token)
    initial_counts = (
        (stub.count("register"), stub.count("deregister")) if stub is not None else (0, 0)
    )
    provider = asyncio.create_task(
        provider_runner(
            [
                *args,
                "--service",
                name,
                "--service-token",
                token,
                "--host",
                host,
                "--port",
                "0",
                "--ttl",
                "1",
                "--registration-port",
                "1",
                "--skill-service",
                name,
                "--skill-refresh-interval",
                "0.2",
                *provider_arguments,
            ]
        )
    )
    probe = None
    instance_id = None
    registration_port = None
    business_port = None
    try:
        probe = _common.context(_common.parser("Probe").parse_args(args), component="probe")
        consumer = ConsumerAPI(probe)
        request = GetAllInstancesRequest(namespace=namespace, service=name, timeout=1000)

        async def registered():
            snapshot = await consumer.async_get_all_instances(request)
            return next(
                (
                    instance
                    for instance in snapshot.get_instances()
                    if instance.get_metadata().get("ai-agent-name") == name
                    and instance.is_healthy()
                    and not instance.is_isolated()
                ),
                None,
            )

        instance = await eventually(registered, task=provider)
        instance_id = instance.get_id()
        assert instance_id
        if ownership is not None:
            record_ownership(ownership, instance_id, token)
        card_payload, interfaces = assert_instance_agent_card(instance, name, host)
        assert card_payload.get("skills", []) == []
        registration_port = instance.get_port()
        business_port = urlsplit(interfaces[0]["url"]).port
        assert business_port and business_port != registration_port
        before_mount = await consumer.async_get_all_instances(request)
        assert not [
            item
            for item in before_mount.get_extended_metadata()
            if item.agent_skill is not None
        ], "Agent service unexpectedly had a mounted Skill before mount"

        initial = await call_card_interface(
            card_payload,
            "JSONRPC",
            "1.0",
            "/skill-list",
        )
        assert initial == "No skills"

        if stub is None:
            await asyncio.to_thread(
                update_service_skill_mounts,
                address,
                namespace,
                name,
                [mount],
                token,
            )
        else:
            with stub.lock:
                stub.mounted_services.add(name)
                stub.revision += 1

        async def mounted_reply():
            listing = await call_card_interface(
                card_payload,
                "JSONRPC",
                "1.0",
                "/skill-list",
            )
            if listing != skill_name:
                return None
            return [
                listing,
                await call_card_interface(
                    card_payload,
                    "JSONRPC",
                    "1.0",
                    f"/skill {skill_name}",
                ),
            ]

        replies = await eventually(mounted_reply, timeout=20, task=provider)
        assert replies[1]
        if framework == "agentscope":
            assert replies[1].startswith(f"{skill_name}\n\n")
        assert not provider.done(), "Provider exited while the dynamic Skill was applied"

        async def mounted_snapshot():
            response = await consumer.async_get_all_instances(request)
            mounted = [
                item.agent_skill
                for item in response.get_extended_metadata()
                if item.agent_skill is not None
                and item.agent_skill.name == mount["name"]
                and item.agent_skill.version == skill_version
            ]
            return response if mounted else None

        snapshot = await eventually(mounted_snapshot, timeout=10, task=provider)
        current = next(
            (item for item in snapshot.get_instances() if item.get_id() == instance_id),
            None,
        )
        assert current is not None, "Dynamic mount replaced the registered instance"
        assert current.get_host() == host
        assert current.get_port() == registration_port
        _, current_interfaces = assert_instance_agent_card(current, name, host)
        assert urlsplit(current_interfaces[0]["url"]).port == business_port
        mounts = [
            item.agent_skill
            for item in snapshot.get_extended_metadata()
            if item.agent_skill is not None and item.agent_skill.name == mount["name"]
        ]
        assert mounts and mounts[0].version == skill_version
        if stub is not None:

            async def heartbeat_seen():
                return stub.count("heartbeat") > 0

            await eventually(heartbeat_seen, timeout=5, task=provider)
        else:
            await asyncio.sleep(3.2)
            assert await registered(), "TTL 1 provider disappeared after dynamic mount"
        await hold_for_cleanup(label)
    finally:
        provider.cancel()
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await provider
            if probe is not None and instance_id is not None:

                async def deregistered():
                    snapshot = await ConsumerAPI(probe).async_get_all_instances(
                        GetAllInstancesRequest(namespace=namespace, service=name, timeout=1000),
                    )
                    return all(item.get_id() != instance_id for item in snapshot.get_instances())

                await eventually(deregistered)
        finally:
            if probe is not None:
                await asyncio.to_thread(probe.destroy)
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family) as reserved:
        reserved.bind((host, 0))
        control_port = reserved.getsockname()[1]
    with socket.socket(family) as control:
        control.settimeout(1)
        port_probe_available = control.connect_ex((host, control_port)) != 0
    if port_probe_available:
        with socket.socket(family) as client:
            client.settimeout(1)
            assert client.connect_ex((host, business_port)) != 0, (
                "A2A listener remained open after shutdown"
            )
    if stub is not None:
        assert (
            stub.count("register") - initial_counts[0] == 1
            and stub.count("deregister") - initial_counts[1] == 1
        )
        assert not stub.instances
        heartbeats = stub.count("heartbeat")
        await asyncio.sleep(1.2)
        assert stub.count("heartbeat") == heartbeats, "Heartbeat continued after deregistration"
    return {
        "framework": framework,
        "service": name,
        "instance_id": instance_id,
        "host": host,
        "registration_port": registration_port,
        "business_port": business_port,
        "skill_name": skill_name,
        "skill_version": skill_version,
        "initial_reply": initial,
        "replies": replies,
        "mounted_after_registration": True,
        "same_instance": True,
        "deregistered": True,
    }


async def verify_dynamic_skill_a2a(address, namespace, token, stub):
    """Verify AgentScope dynamic Skill mounting through the dedicated example."""
    name = service_name("a2a-dynamic-skill") if stub is None else "offline-dynamic-skill-agent"
    return await _verify_dynamic_skill_agent(
        address,
        namespace,
        token,
        stub,
        framework="agentscope",
        name=name,
        provider_runner=agentscope_dynamic_agent.main,
        provider_arguments=("--multi-interface",),
        label="AgentScope dynamic Skill A2A provider",
    )


async def verify_langgraph_dynamic_skill_a2a(address, namespace, token, stub):
    """Verify LangGraph dynamic Skill mounting through the dedicated example."""
    name = (
        langgraph_service_name("a2a-dynamic-skill")
        if stub is None
        else "offline-langgraph-dynamic-skill-agent"
    )
    return await _verify_dynamic_skill_agent(
        address,
        namespace,
        token,
        stub,
        framework="langgraph",
        name=name,
        provider_runner=langgraph_dynamic_agent.main,
        label="LangGraph dynamic Skill A2A provider",
    )


async def verify_skills(demo, address, namespace, stub):
    args = sdk_arguments(address, namespace)
    version = os.getenv("POLARIS_SKILL_VERSION", "") if stub is None else "code-v1"
    names = []
    if stub is None and demo == "published":
        skill_name, discovered_version = await real_skill_reference(
            address,
            namespace,
            entry=__file__,
        )
        names = [skill_name]
        version = version or discovered_version
    service = (
        (os.environ["POLARIS_AGENT_SERVICE"] if stub is None else "mounted-agent")
        if demo == "mounted"
        else ""
    )
    demo_args = [*args, "--version", "" if stub is not None and demo == "published" else version]
    if demo == "published":
        for name in names:
            demo_args += ["--name", name]
        await published_demo.main(demo_args)
    else:
        await mounted_demo.main([*demo_args, "--service", service])
    previous_downloads = stub.count("download_skill") if stub is not None else 0
    sdk = _common.context(_common.parser("Probe").parse_args(args), component="probe")
    log_manager = _common.ai_log_manager(sdk, entry=__file__)
    directories = []
    try:
        if stub is not None and demo == "published":
            stub.failed_downloads.add("weather")
        async with PolarisSkillLoader(
            sdk,
            namespace,
            names=names,
            service_name=service,
            version=version,
            list_limit=1,
            timeout=5000,
            logger=log_manager.get_logger("skill"),
        ) as loader:
            toolkit = Toolkit(skills_or_loaders=[loader])
            instructions = await toolkit.get_skill_instructions()
            skills = await loader.list_skills()
            instructions = await toolkit.get_skill_instructions()
            assert skills and instructions, "No readable Skills were loaded"
            cached = await loader.list_skills()
            assert [id(skill) for skill in skills] == [id(skill) for skill in cached]
            for skill in skills:
                path = Path(skill.dir)
                assert skill.name and skill.description and (path / "SKILL.md").is_file()
                assert skill.name in instructions
                assert skill.markdown.strip(), "Skill instructions were empty"
                directories.append(path)
                if stub is not None:
                    assert (path / "references.txt").read_text() == f"{skill.name} reference"
            if stub is not None:
                expected = ["weather"] if demo == "mounted" else ["weather", "lookup"]
                assert [skill.name for skill in skills] == expected
                downloads = [
                    request for method, request in stub.calls if method == "download_skill"
                ]
                assert all(request.format == "zip" for request in downloads)
                if demo == "mounted":
                    assert not stub.count("list_skills"), "Mounted loader listed unrelated Skills"
                    assert {request.version for request in downloads} == {"mounted-v2"}
                else:
                    assert {request.version for request in downloads[:previous_downloads]} == {
                        "published-v1"
                    }
                    assert {request.version for request in downloads[previous_downloads:]} == {
                        "code-v1"
                    }
                    assert any(
                        method == "list_skills" and request.offset == 1
                        for method, request in stub.calls
                    ), "Pagination was not exercised"
        assert all(not directory.exists() for directory in directories)
        assert not sdk.is_destroy(), "Loader destroyed a borrowed SDKContext"
    finally:
        try:
            await log_manager.async_close()
        finally:
            await asyncio.to_thread(sdk.destroy)
    return {
        "skills": [skill.name for skill in skills],
        "temporary_assets_removed": True,
        "mounted_service": service,
    }


async def verify_mcp(address, namespace, stub):
    service = os.getenv("POLARIS_MCP_SERVICE") if stub is None else "offline-mcp"
    result = await mcp_demo.main(
        [
            *sdk_arguments(address, namespace),
            "--service",
            service,
            "--protocol-version",
            "2025-06-18",
        ]
    )
    assert result["instances"]
    assert result["url"].endswith("/mcp")
    assert result["protocol"] == "mcp-streamable-http"
    assert isinstance(result["disabled_tools"], list)
    if stub is not None:
        assert result["disabled_tools"] == ["disabled_tool"]
    if stub is not None:
        assert stub.count("get_contract") >= 1
    return {
        "mcp_service": service,
        "url": result["url"],
        "disabled_tools": result["disabled_tools"],
    }


async def verify_mcp_agent(address, namespace, stub):
    host = registration_host(address, stub)
    service = service_name("mcp-agent")
    ownership = own_service(address, namespace, service) if stub is None else None
    demo_args = [
        *sdk_arguments(address, namespace),
        "--service",
        service,
        "--host",
        host,
        "--port",
        "0",
        "--ttl",
        "1",
        "--message",
        "hello over MCP",
    ]
    result = await mcp_agent_demo.main(
        demo_args
    )
    assert result["protocol"] == "mcp-streamable-http"
    assert result["host"] == host
    assert "echo_text" in result["tools"]
    assert "MCP echo: hello over MCP" in result["reply"]
    if ownership is not None:
        record_ownership(ownership, result["instance_id"])
    if stub is not None:
        assert stub.count("register") == 1
        assert stub.count("deregister") == 1
        assert not stub.instances
    elif retain_requested():
        token = (
            os.getenv("POLARIS_E2E_SERVICE_TOKEN")
            or os.getenv("POLARIS_SERVICE_TOKEN", "")
        )
        retained, record, _ = start_retained_provider(
            [*demo_args, "--serve-only"],
            service_token=token,
            entry=REPO / "examples/agentscope/mcp/agent/main.py",
            log_name="retained-provider.log",
        )
        try:
            instance = await wait_for_registered_instance(
                address,
                namespace,
                service,
                exclude_ids=(result["instance_id"],),
                process=retained,
            )
            if ownership is not None:
                record_ownership(ownership, instance.get_id(), token)
            result = {**result, "retained": True, "retained_pid": retained.pid}
        except BaseException:
            stop_retained_provider(retained, record)
            raise
    return result


async def verify_skill_console(address, namespace, stub):
    if stub is None:
        skill_name, skill_version = await real_skill_reference(
            address,
            namespace,
            entry=__file__,
        )
    else:
        skill_name, skill_version = "weather", ""
    result = await skill_console_demo.main(
        [
            *sdk_arguments(address, namespace),
            "--skill-name",
            skill_name,
            "--skill-version",
            skill_version,
            "--message",
            "/skill-list",
            "--message",
            f"/skill {skill_name}",
        ]
    )
    assert result[0] == skill_name
    assert result[1].startswith(f"{skill_name}\n\n")
    return {
        "skill_name": skill_name,
        "skill_version": skill_version,
        "replies": result,
    }


async def verify_runtime(address, namespace, stub):
    arguments = [*sdk_arguments(address, namespace), "--load-skills"]
    if stub is None:
        skill_name, _ = await real_skill_reference(
            address,
            namespace,
            entry=__file__,
        )
    else:
        skill_name = "weather"
    if skill_name:
        arguments += ["--skill-name", skill_name]
    result = await runtime_demo.main(arguments)
    assert result["borrowed_context"]
    assert result["a2a_resolver"] and result["a2a_registrar"]
    assert result["mcp_resolver"] is False
    assert skill_name in result["skill_names"]
    return result


async def verify_runtime_multi(address, namespace, stub):
    if stub is None:
        skill_name, skill_version = await real_skill_reference(
            address,
            namespace,
            entry=__file__,
        )
    else:
        skill_name, skill_version = "weather", ""
    result = await runtime_multi_demo.main(
        [
            *sdk_arguments(address, namespace),
            "--skill-name",
            skill_name,
            "--skill-version",
            skill_version,
        ]
    )
    assert result["agent_count"] == 2
    assert result["shared_toolkit"]
    assert skill_name in result["first_reply"]
    assert result["second_reply"].startswith(f"{skill_name}\n\n")
    return result


def _json_request(url, *, method="GET", body=None, timeout=10):
    import urllib.request

    headers = {"Content-Type": "application/json"} if body is not None else {}
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers=headers,
        method=method,
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


async def verify_agent_service(address, namespace, stub):
    service = service_name("agent-service")
    host = registration_host(address, stub)
    ownership = own_service(address, namespace, service) if stub is None else None
    if stub is None:
        skill_name, skill_version = await real_skill_reference(
            address,
            namespace,
            entry=__file__,
        )
    else:
        skill_name, skill_version = "weather", ""
    ready_file = Path.cwd() / "agent-service-ready.json"
    task = asyncio.create_task(
        agent_service_demo.main(
            [
                *sdk_arguments(address, namespace),
                "--service",
                service,
                "--host",
                host,
                "--port",
                "0",
                "--ttl",
                "1",
                "--ready-file",
                str(ready_file),
                "--load-skills",
                "--skill-name",
                skill_name,
                "--skill-version",
                skill_version,
            ]
        )
    )
    probe = None
    instance_id = None
    try:

        async def ready():
            if ready_file.is_file():
                return json.loads(ready_file.read_text(encoding="utf-8"))
            return None

        descriptor = await eventually(ready, timeout=20, task=task)
        instance_id = descriptor["instance_id"]
        assert descriptor["host"] == host
        if ownership is not None:
            record_ownership(ownership, instance_id)
        probe = _common.context(
            _common.parser("Service probe").parse_args(sdk_arguments(address, namespace)),
            component="service-probe",
        )
        consumer = ConsumerAPI(probe)

        async def registered():
            snapshot = await consumer.async_get_all_instances(
                GetAllInstancesRequest(
                    namespace=namespace,
                    service=service,
                    timeout=1000,
                )
            )
            return next(
                (item for item in snapshot.get_instances() if item.get_id() == instance_id),
                None,
            )

        instance = await eventually(registered, task=task)
        assert instance.get_metadata().get("ai-agent-name") == service
        endpoint = descriptor["endpoint"]
        health = await asyncio.to_thread(_json_request, f"{endpoint}/health")
        assert health["status"] == "ok"
        assert health["skills"]
        first = await asyncio.to_thread(
            _json_request,
            f"{endpoint}/chat",
            method="POST",
            body={"session_id": "first", "message": "/skill-list"},
        )
        second = await asyncio.to_thread(
            _json_request,
            f"{endpoint}/chat",
            method="POST",
            body={"session_id": "second", "message": "plain service message"},
        )
        assert skill_name in first["reply"]
        assert second["reply"] == "Echo: plain service message"
        health = await asyncio.to_thread(_json_request, f"{endpoint}/health")
        assert health["sessions"] == 2
        await hold_for_cleanup("AgentScope Agent service")
    finally:
        task.cancel()
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if probe is None:
                probe = _common.context(
                    _common.parser("Service probe").parse_args(sdk_arguments(address, namespace)),
                    component="service-probe",
                )
            if instance_id is not None:
                consumer = ConsumerAPI(probe)

                async def deregistered():
                    snapshot = await consumer.async_get_all_instances(
                        GetAllInstancesRequest(
                            namespace=namespace,
                            service=service,
                            timeout=1000,
                        )
                    )
                    return all(
                        instance.get_id() != instance_id for instance in snapshot.get_instances()
                    )

                await eventually(deregistered)
        finally:
            if probe is not None:
                await asyncio.to_thread(probe.destroy)
    if stub is not None:
        assert not stub.instances
    return {
        "service": service,
        "host": host,
        "skill_name": skill_name,
        "sessions": 2,
        "http_verified": True,
        "deregistered": True,
    }


async def verify_langgraph_mcp(address, namespace, token, stub):
    args = sdk_arguments(address, namespace)
    if stub is None:
        result = await langgraph_mcp.main([
            *args, "--service", os.environ["POLARIS_MCP_SERVICE"], "--discovery-only",
        ])
        assert isinstance(result["disabled_tools"], list)
        return result

    offline_contract = await langgraph_mcp.main([
        *args, "--service", "offline-mcp", "--discovery-only",
    ])
    assert offline_contract["disabled_tools"] == ["disabled_tool"]

    service = "offline-langgraph-probe-mcp"
    provider = asyncio.create_task(langgraph_mcp_agent.main([
        *args, "--service", service, "--host", "127.0.0.1", "--serve-only", "--service-token", token,
    ]))

    async def contract_published():
        return stub.count("report_contract") == 1

    try:
        await eventually(contract_published, task=provider)
        contract = await langgraph_mcp.main([*args, "--service", service, "--discovery-only"])
        result = await langgraph_mcp.main([*args, "--service", service])
    finally:
        provider.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await provider
    assert contract["contract_version"] == "1.0.0"
    assert contract["instance_id"] == result["instance_id"]
    assert isinstance(contract["disabled_tools"], list)
    assert result["tools"] == [f"mcp__{service}__echo_text"]
    assert stub.count("report_contract") == 1 and stub.count("get_contract") > 0
    assert not stub.instances
    return result


async def verify_langgraph_mcp_agent(address, namespace, token, stub):
    args = sdk_arguments(address, namespace)
    host = registration_host(address, stub)
    transports = ("streamable-http", "sse", "stdio") if stub is not None else ("streamable-http",)
    results = []
    for transport in transports:
        service = service_name("langgraph-mcp")
        ownership = own_service(address, namespace, service) if stub is None else None
        result = await langgraph_mcp_agent.main([
            *args, "--service", service, "--host", host, "--service-token", token,
            "--transport", transport, "--message", "hello over LangGraph MCP",
        ])
        assert result["reply"] == "MCP echo: hello over LangGraph MCP"
        if ownership is not None:
            record_ownership(ownership, result["instance_id"], token)
        results.append(result)
    if retain_requested() and stub is None and results:
        retained, record, _ = start_retained_provider(
            [
                *args,
                "--service",
                service,
                "--host",
                host,
                "--transport",
                "streamable-http",
                "--serve-only",
            ],
            service_token=token,
            entry=REPO / "examples/langgraph/mcp/agent/main.py",
            log_name="retained-provider.log",
        )
        try:
            instance = await wait_for_registered_instance(
                address,
                namespace,
                service,
                exclude_ids=(results[-1]["instance_id"],),
                process=retained,
            )
            record_ownership(ownership, instance.get_id(), token)
            results[-1]["retained"] = True
            results[-1]["retained_pid"] = retained.pid
        except BaseException:
            stop_retained_provider(retained, record)
            raise
    if stub is not None:
        assert stub.count("register") == stub.count("deregister") == 2
        assert stub.count("report_contract") == 2
        assert not stub.instances
    return {"transports": results}


async def verify_langgraph_skills(demo, address, namespace, token, stub):
    """Create one independent LangGraph Agent service for each Skill scenario."""
    kind = {
        "langgraph-published": "skill-published",
        "langgraph-mounted": "skill-mounted",
        "langgraph-skill-console": "skill-console",
    }[demo]
    name = f"offline-{kind}" if stub is not None else langgraph_service_name(kind)
    if demo == "langgraph-mounted":
        if stub is None:
            resource, version = await real_skill_resource(
                address,
                namespace,
                entry=__file__,
            )
            skill = resource.name
            mount = skill_mount(resource, version)
        else:
            skill, version, mount = "weather", "mounted-v2", None
    else:
        if stub is None:
            skill, version = await real_skill_reference(
                address,
                namespace,
                entry=__file__,
            )
        else:
            skill, version = "weather", "published-v1"
        mount = None

    host = registration_host(address, stub)
    args = sdk_arguments(address, namespace)
    ownership = own_service(address, namespace, name) if stub is None else None
    if stub is None:
        ensure_ai_agent_service(address, namespace, name, token)
        capture_owned_service_identity(ownership, token)
        if demo == "langgraph-mounted":
            await asyncio.to_thread(
                update_service_skill_mounts,
                address,
                namespace,
                name,
                [mount],
                token,
            )
    elif demo == "langgraph-mounted":
        with stub.lock:
            stub.mounted_services.add(name)
            stub.revision += 1

    provider_args = [
        *args,
        "--service",
        name,
        "--service-token",
        token,
        "--host",
        host,
        "--port",
        "0",
        "--ttl",
        "1",
        "--registration-port",
        "1",
    ]
    if demo == "langgraph-mounted":
        provider_args += [
            "--skill-source",
            "mounted",
            "--skill-service",
            name,
            "--skill-refresh-interval",
            "0",
        ]
    else:
        provider_args += [
            "--skill-source",
            "published",
            "--skill-name",
            skill,
            "--skill-version",
            version,
        ]
    messages = ["/skill-list", f"/skill {skill}"]
    if demo == "langgraph-skill-console":
        messages = messages * 2
    initial_counts = (
        (stub.count("register"), stub.count("deregister")) if stub is not None else (0, 0)
    )
    provider = asyncio.create_task(langgraph_a2a_provider.run(provider_args))
    probe = None
    instance_id = None
    try:
        probe = _common.context(
            _common.parser("LangGraph Skill probe").parse_args(args),
            component="langgraph-skill-probe",
        )
        consumer = ConsumerAPI(probe)
        request = GetAllInstancesRequest(namespace=namespace, service=name, timeout=1000)

        async def registered():
            snapshot = await consumer.async_get_all_instances(request)
            return next(
                (
                    item
                    for item in snapshot.get_instances()
                    if item.get_metadata().get("ai-agent-name") == name
                    and item.is_healthy()
                    and not item.is_isolated()
                ),
                None,
            )

        instance = await eventually(registered, task=provider)
        instance_id = instance.get_id()
        assert instance_id
        if ownership is not None:
            record_ownership(ownership, instance_id, token)
        card_payload, interfaces = assert_instance_agent_card(instance, name, host)
        assert len(interfaces) == 1
        registration_port = instance.get_port()
        business_port = urlsplit(interfaces[0]["url"]).port
        assert business_port and business_port != registration_port
        if demo in ("langgraph-published", "langgraph-skill-console"):
            assert [item["id"] for item in card_payload.get("skills", [])] == [skill]

        replies = [
            await call_card_interface(card_payload, "JSONRPC", "1.0", message)
            for message in messages
        ]
        expected_listings = [skill] * (len(messages) // 2)
        assert replies[0::2] == expected_listings
        assert all(replies[1::2])
        if stub is not None:
            assert replies[1::2] == ["Use references.txt for weather."] * (
                len(messages) // 2
            )
        current = await registered()
        assert current is not None and current.get_id() == instance_id
        if stub is not None:

            async def heartbeat_seen():
                return stub.count("heartbeat") > 0

            await eventually(heartbeat_seen, timeout=5, task=provider)
        await hold_for_cleanup("LangGraph Skill Agent provider")
    finally:
        provider.cancel()
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await provider
            if probe is not None and instance_id is not None:

                async def deregistered():
                    snapshot = await ConsumerAPI(probe).async_get_all_instances(
                        GetAllInstancesRequest(namespace=namespace, service=name, timeout=1000),
                    )
                    return all(item.get_id() != instance_id for item in snapshot.get_instances())

                await eventually(deregistered)
        finally:
            if probe is not None:
                await asyncio.to_thread(probe.destroy)
    if stub is not None:
        assert stub.count("register") - initial_counts[0] == 1
        assert stub.count("deregister") - initial_counts[1] == 1
        assert not stub.instances
        if demo == "langgraph-mounted":
            assert not stub.count("list_skills")
    return {
        "service": name,
        "instance_id": instance_id,
        "host": host,
        "skills": [{"name": skill, "version": version}],
        "replies": replies,
        "deregistered": True,
    }


async def verify_langgraph_agentcard(address, namespace, token, stub):
    """Exercise dynamic Skills, same-instance card updates and cross-framework A2A."""
    args = sdk_arguments(address, namespace)
    name = langgraph_service_name("a2a-agentcard")
    mcp_name = langgraph_service_name("a2a-agentcard-mcp")
    host = registration_host(address, stub)
    ownership = own_service(address, namespace, name) if stub is None else None
    mcp_ownership = own_service(address, namespace, mcp_name) if stub is None else None
    if stub is None:
        resource, version = await real_skill_resource(address, namespace, entry=__file__)
        skill = resource.name
        mount = skill_mount(resource, version)
    else:
        skill, version = "weather", "mounted-v2"
        mount = None
    sdk = _common.context(_common.parser("AgentCard probe").parse_args(args), component="graph-card")
    consumer = ConsumerAPI(sdk)
    query = GetAllInstancesRequest(namespace=namespace, service=name, timeout=1000)
    ready = asyncio.get_running_loop().create_future()

    def on_ready(registration, loader):
        ready.set_result((registration, loader))

    async def get_instance():
        snapshot = await consumer.async_get_all_instances(query)
        if snapshot is None:
            return None
        return next((row for row in snapshot.get_instances() if row.is_healthy()
                     and not row.is_isolated() and row.get_metadata().get("ai-agent-name") == name),
                    None)

    async with PolarisLangGraphContext(namespace, sdk_context=sdk) as polaris:
        async with langgraph_mcp_agent.echo_server(
            polaris, mcp_name, host, token=token,
        ) as (mcp_instance, _, _), _common.ai_logging(sdk, entry=__file__):
            if mcp_ownership is not None:
                record_ownership(mcp_ownership, mcp_instance.instance_id, token)
            provider = asyncio.create_task(langgraph_a2a_provider.run(
                [*args, "--service", name, "--service-token", token,
                 "--host", host, "--port", "0", "--registration-port", "18101",
                 "--multi-protocol", "--skill-source", "mounted",
                 "--skill-refresh-interval", "0", "--mcp-service", mcp_name],
                on_ready=on_ready,
            ))
            try:
                instance = await eventually(get_instance, task=provider)
                instance_id = instance.get_id()
                if ownership is not None:
                    record_ownership(ownership, instance_id, token)
                card_payload, interfaces = assert_instance_agent_card(
                    instance, name, host, registration_port=18101,
                )
                raw_card = instance.get_metadata()["ai-agent-card"]
                assert len(interfaces) == 3
                assert card_payload.get("skills", []) == []
                assert await call_card_interface(raw_card, "JSONRPC", "1.0", "/skill-list") == "No skills"
                if stub is None:
                    await asyncio.to_thread(update_service_skill_mounts,
                                            address, namespace, name, [mount], token)
                else:
                    with stub.lock:
                        stub.mounted_services.add(name)
                        stub.revision += 1

                async def skill_visible():
                    return await call_card_interface(raw_card, "JSONRPC", "1.0", "/skill-list") == skill

                await eventually(skill_visible, task=provider)
                registration, loader = await ready
                assert (await registration.card_modifier(None)).skills == []
                async with loader.snapshot() as snapshot:
                    card = await registration.card_modifier(None)
                    card.skills.extend(langgraph_a2a_provider.public_skills(snapshot))
                    assert snapshot.get(skill).version == version
                update = await registration.async_update_card(card, verify_timeout=15)
                assert update.status == "visible" and update.instance_id == instance_id

                async def public_instance():
                    row = await get_instance()
                    if row is None or row.get_id() != instance_id:
                        return None
                    return row if skill in row.get_metadata()["ai-agent-card"] else None

                updated = await eventually(public_instance, task=provider)
                published = updated.get_metadata()["ai-agent-card"]
                for binding, protocol in (("JSONRPC", "1.0"), ("JSONRPC", "0.3"), ("HTTP+JSON", "1.0")):
                    reply = await call_card_interface(published, binding, protocol, f"/skill {skill}")
                    assert reply.startswith("MCP echo: "), reply
                reply = await langgraph_a2a_consumer.main([
                    *args, "--service", name, "--message", f"/skill {skill}",
                ])
                assert reply.startswith("MCP echo: ")
                for binding in ("JSONRPC", "HTTP+JSON"):
                    agentscope_reply = await consumer_demo.main([
                        *args, "--service", name, "--protocol-binding", binding,
                        "--message", f"/skill {skill}",
                    ])
                    assert agentscope_reply == reply
                route = urlsplit(interfaces[0]["url"])
                async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                    public = await client.get(f"{route.scheme}://{route.netloc}/.well-known/agent-card.json")
                    public.raise_for_status()
                    assert [item["id"] for item in public.json()["skills"]] == [skill]
                if stub is None:
                    await asyncio.to_thread(
                        update_service_skill_mounts, address, namespace, name, [], token,
                    )
                else:
                    with stub.lock:
                        stub.mounted_services.discard(name)
                        stub.revision += 1

                async def skill_removed():
                    return await call_card_interface(
                        published, "JSONRPC", "1.0", "/skill-list",
                    ) == "No skills"

                await eventually(skill_removed, task=provider)
                async with loader.snapshot() as snapshot:
                    assert not snapshot.skills
                    cleared = await registration.card_modifier(None)
                    del cleared.skills[:]
                clear = await registration.async_update_card(cleared, verify_timeout=15)
                assert clear.status == "visible" and clear.instance_id == instance_id
                assert not (await registration.card_modifier(None)).skills
                await hold_for_cleanup("LangGraph AgentCard provider")
            finally:
                provider.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await provider
    if stub is not None:
        assert not stub.instances
    return {
        "service": name, "instance_id": instance_id, "skill": skill, "skill_version": version,
        "card_update": update.status, "binding_count": len(interfaces), "reply": reply,
        "unmount_card_update": clear.status,
    }


async def verify(demo, real):
    namespace = e2e_namespace()
    stub = None if real else RegistryStub(namespace)
    address, token = required_environment(demo) if real else ("offline:8091", "offline-token")
    contexts = []
    initialize = _common.init_context_by_config

    def tracked_context(*args, **kwargs):
        sdk = initialize(*args, **kwargs)
        contexts.append(sdk)
        return sdk

    boundary = (
        patch.dict("os.environ", scenario_environment(address)) if real else offline_registry(stub)
    )
    with boundary, patch.object(_common, "init_context_by_config", tracked_context):
        try:
            if real and retain_requested() and demo == "a2a":
                result = await verify_retained_a2a(address, namespace, token)
            else:
                result = (
                    await verify_a2a(address, namespace, token, stub)
                    if demo == "a2a"
                    else await verify_streaming_provider(address, namespace, token, stub)
                    if demo == "streaming-provider"
                    else await verify_state_resume(address, namespace, token, stub)
                    if demo == "state-resume"
                    else await verify_skill_a2a(address, namespace, token, stub)
                    if demo == "skill-a2a"
                    else await verify_dynamic_skill_a2a(address, namespace, token, stub)
                    if demo == "dynamic-skill-a2a"
                    else await verify_mcp(address, namespace, stub)
                    if demo == "mcp"
                    else await verify_mcp_agent(address, namespace, stub)
                    if demo == "mcp-agent"
                    else await verify_runtime(address, namespace, stub)
                    if demo == "runtime"
                    else await verify_runtime_multi(address, namespace, stub)
                    if demo == "runtime-multi"
                    else await verify_skill_console(address, namespace, stub)
                    if demo == "skill-console"
                    else await verify_agent_service(address, namespace, stub)
                    if demo == "agent-service"
                    else await verify_auto_discovery(address, namespace, token, stub)
                    if demo == "auto-discovery"
                    else await verify_langgraph_auto_discovery(address, namespace, token, stub)
                    if demo == "langgraph-auto-discovery"
                    else await verify_langgraph_a2a(address, namespace, token, stub)
                    if demo == "langgraph-a2a"
                    else await verify_langgraph_remote_graph(address, namespace, token, stub)
                    if demo == "langgraph-remote-graph"
                    else await verify_langgraph_mcp(address, namespace, token, stub)
                    if demo == "langgraph-mcp"
                    else await verify_langgraph_mcp_agent(address, namespace, token, stub)
                    if demo == "langgraph-mcp-agent"
                    else await verify_langgraph_agentcard(address, namespace, token, stub)
                    if demo == "langgraph-agentcard"
                    else await verify_langgraph_dynamic_skill_a2a(
                        address, namespace, token, stub,
                    )
                    if demo == "langgraph-dynamic-skill-a2a"
                    else await verify_langgraph_skills(demo, address, namespace, token, stub)
                    if demo.startswith("langgraph-")
                    else await verify_skills(demo, address, namespace, stub)
                )
        finally:
            for sdk in reversed(contexts):
                await asyncio.to_thread(sdk.destroy)
        for sdk in contexts:
            assert sdk.is_destroy() and not sdk.get_engine().thread.is_alive()
            flow = sdk.get_engine().skill_flow
            if flow is not None:
                assert not flow.persistence.write_thread.is_alive()
        assert len({sdk.get_client_id() for sdk in contexts}) == len(contexts)
    expected_ai_categories = {
        "a2a": ("a2a",),
        "streaming-provider": ("a2a",),
        "state-resume": ("a2a",),
        "skill-a2a": ("a2a", "agentscope", "skill"),
        "dynamic-skill-a2a": ("a2a", "agentscope", "skill"),
        "mcp": ("mcp",),
        "mcp-agent": ("mcp",),
        "published": ("skill",),
        "mounted": ("skill",),
        "runtime": ("base", "skill", "a2a"),
        "runtime-multi": ("base", "agentscope", "skill"),
        "skill-console": ("agentscope", "skill"),
        "agent-service": ("agentscope", "skill"),
        "auto-discovery": ("base", "a2a"),
        "langgraph-auto-discovery": ("a2a",),
        "langgraph-a2a": ("a2a",),
        "langgraph-dynamic-skill-a2a": ("a2a", "skill"),
        "langgraph-remote-graph": ("langgraph",),
        "langgraph-mcp": ("mcp",),
        "langgraph-mcp-agent": ("mcp",),
        "langgraph-published": ("a2a", "skill"),
        "langgraph-mounted": ("a2a", "skill"),
        "langgraph-skill-console": ("a2a", "skill"),
        "langgraph-agentcard": ("a2a", "skill", "mcp"),
    }[demo]
    ai_logs = assert_ai_logs(*expected_ai_categories)
    result.update(
        demo=demo,
        mode="real" if real else "offline",
        namespace=namespace,
        contexts_stopped=len(contexts),
        ai_logs=ai_logs,
    )
    print(json.dumps(result), flush=True)


def main():
    arguments = argparse.ArgumentParser(description=__doc__)
    arguments.add_argument(
        "--demo",
        choices=(
            "a2a",
            "streaming-provider",
            "state-resume",
            "skill-a2a",
            "dynamic-skill-a2a",
            "mcp",
            "mcp-agent",
            "published",
            "mounted",
            "runtime",
            "runtime-multi",
            "skill-console",
            "agent-service",
            "auto-discovery",
            "langgraph-auto-discovery",
            "langgraph-a2a",
            "langgraph-remote-graph",
            "langgraph-mcp",
            "langgraph-mcp-agent",
            "langgraph-published",
            "langgraph-mounted",
            "langgraph-skill-console",
            "langgraph-agentcard",
            "langgraph-dynamic-skill-a2a",
        ),
        required=True,
    )
    arguments.add_argument("--real", action="store_true")
    args = arguments.parse_args()
    with verification_directory(__file__):
        asyncio.run(verify(args.demo, args.real))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
