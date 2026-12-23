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

"""AgentScope tools and run middleware for Polaris A2A auto discovery."""

from __future__ import annotations

import inspect
import threading
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass

from agentscope.event import (
    ExternalExecutionResultEvent,
    ReplyStartEvent,
    RequireExternalExecutionEvent,
    RequireUserConfirmEvent,
    UserConfirmResultEvent,
)
from agentscope.middleware import MiddlewareBase
from agentscope.permission import PermissionBehavior, PermissionDecision

from polaris_ai.a2a.auto_discovery import (
    DEFAULT_INVOCATION_TIMEOUT_SECONDS,
    DISCOVER_AGENTS_TOOL_NAME,
    INVOKE_AGENT_TOOL_NAME,
    AutoDiscoveryRun,
    PolarisAutoDiscovery,
)
from polaris_ai.a2a.chain import get_chain_context, new_chain_context
from polaris_ai.log import get_ai_logger

DISCOVER_AGENTS_DESCRIPTION = (
    "Find authorized A2A Agents that can help with a task. "
    "Use a returned candidate_id with invoke_agent. "
    "If the result contains fallback, use its status and result."
)
INVOKE_AGENT_DESCRIPTION = (
    "Invoke one Agent selected from the latest discover_agents result."
)

DISCOVER_AGENTS_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Task description used to find a suitable Agent",
            "minLength": 1,
            "maxLength": 4096,
        },
        "top_k": {
            "type": "integer",
            "description": "Maximum candidates to return, from 1 to 10",
            "minimum": 1,
            "maximum": 10,
        },
    },
    "required": ["query"],
    "additionalProperties": False,
}
INVOKE_AGENT_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "candidate_id": {
            "type": "string",
            "description": "Opaque candidate ID returned by discover_agents",
            "minLength": 1,
        },
        "task": {
            "type": "string",
            "description": "Task delegated to the selected Agent",
            "minLength": 1,
            "maxLength": 65536,
        },
    },
    "required": ["candidate_id", "task"],
    "additionalProperties": False,
}
DISCOVERY_TOOL_NAMES = (DISCOVER_AGENTS_TOOL_NAME, INVOKE_AGENT_TOOL_NAME)
DEFAULT_PENDING_TTL_SECONDS = 300.0
MAX_PENDING_RECORDS = 256


@dataclass
class _RunBinding:
    controller: PolarisAutoDiscovery
    run: AutoDiscoveryRun | None
    agent: object


@dataclass
class _PendingRun:
    root_task: str
    static_matched: bool
    chain: object
    deadline: float | None
    credential: str
    principal: str
    tenant: str
    caller_key: str
    fallback_attempted: bool
    expires_at: float


_current_binding: ContextVar[_RunBinding | None] = ContextVar(
    "polaris_auto_discovery_run_binding", default=None,
)


def get_auto_discovery_binding() -> _RunBinding | None:
    """Return the run binding active in this execution context."""
    return _current_binding.get()


def _agent_name(agent) -> str:
    """Return the Agent name so a run never discovers its own coordinator."""
    return str(getattr(agent, "name", "") or "")


class PolarisAutoDiscoveryTools:
    """Own the two fixed FunctionTools bound to one auto-discovery controller."""

    def __init__(self, controller: PolarisAutoDiscovery, *, logger=None):
        if controller is None:
            raise ValueError("A PolarisAutoDiscovery controller is required")
        self.controller = controller
        self.logger = logger if logger is not None else get_ai_logger("a2a")
        from agentscope.tool import FunctionTool

        permission = PermissionDecision(
            behavior=PermissionBehavior.ALLOW,
            message="Polaris auto discovery enforces run-scoped permissions.",
        )
        self.discover_tool = FunctionTool(
            func=self._discover,
            name=DISCOVER_AGENTS_TOOL_NAME,
            description=DISCOVER_AGENTS_DESCRIPTION,
            input_schema=DISCOVER_AGENTS_INPUT_SCHEMA,
            is_concurrency_safe=False,
            is_read_only=False,
            permission=permission,
        )
        self.invoke_tool = FunctionTool(
            func=self._invoke,
            name=INVOKE_AGENT_TOOL_NAME,
            description=INVOKE_AGENT_DESCRIPTION,
            input_schema=INVOKE_AGENT_INPUT_SCHEMA,
            is_concurrency_safe=False,
            is_read_only=False,
            permission=permission,
        )
        self.tools = (self.discover_tool, self.invoke_tool)

    def _binding(self) -> _RunBinding:
        binding = _current_binding.get()
        if binding is None or binding.controller is not self.controller:
            raise RuntimeError(
                "Polaris auto discovery tools are only available inside a managed reply",
            )
        run = binding.run
        if run is None or run.closed or not run.active:
            raise RuntimeError("Polaris auto discovery run is not active")
        if run.static_matched:
            raise PermissionError(
                "dynamic Agent discovery is disabled for a statically matched run",
            )
        return binding

    async def _discover(self, query: str, top_k: int | None = None) -> dict:
        binding = self._binding()
        result = await binding.controller.discover(binding.run, query, top_k)
        return result.to_output()

    async def _invoke(self, candidate_id: str, task: str) -> dict:
        binding = self._binding()
        result = await binding.controller.invoke(binding.run, candidate_id, task)
        return result.to_output()


def copy_toolkit(toolkit):
    """Rebuild a Toolkit around copied mutable registries without mutating the source."""
    if toolkit is None:
        return None
    from agentscope.tool import Toolkit, ToolGroup

    basic = None
    other = []
    for group in toolkit.tool_groups:
        if group.name == "basic":
            basic = group
            continue
        other.append(ToolGroup(
            name=group.name,
            description=group.description,
            instructions=group.instructions,
            tools=list(group.tools),
            skills_or_loaders=list(group.skills_or_loaders),
            mcps=list(group.mcps),
        ))
    basic_tools = list(basic.tools) if basic is not None else []
    basic_skills = list(basic.skills_or_loaders) if basic is not None else []
    basic_mcps = list(basic.mcps) if basic is not None else []
    return Toolkit(
        tools=basic_tools,
        skills_or_loaders=basic_skills,
        mcps=basic_mcps,
        tool_groups=other or None,
        meta_tool_response_template=toolkit.meta_tool_response_template,
        skill_instruction_template=toolkit.skill_instruction_template,
    )


def build_auto_discovery_toolkit(base_toolkit, tools):
    """Add the two discovery tools on a private Toolkit, rejecting name conflicts."""
    from agentscope.tool import Toolkit

    new_tools = list(tools)
    new_names = {tool.name for tool in new_tools}
    if base_toolkit is None:
        return Toolkit(tools=new_tools)
    existing = set()
    for group in base_toolkit.tool_groups:
        existing.update(tool.name for tool in group.tools)
    conflict = existing & new_names
    if conflict:
        raise ValueError(
            f"Toolkit already defines tool(s) {sorted(conflict)}; "
            "Polaris auto discovery refuses to replace existing tools",
        )
    copied = copy_toolkit(base_toolkit)
    for group in copied.tool_groups:
        if group.name == "basic":
            group.tools.extend(new_tools)
            break
    return copied


class PolarisAutoDiscoveryMiddleware(MiddlewareBase):
    """Bind one run per reply, hide tools statically, and gate permissions."""

    def __init__(
        self,
        controller: PolarisAutoDiscovery,
        *,
        tools: PolarisAutoDiscoveryTools | None = None,
        credential_provider=None,
        principal_provider=None,
        tenant_provider=None,
        deadline_seconds: float | None = None,
        pending_ttl: float = DEFAULT_PENDING_TTL_SECONDS,
        logger=None,
    ):
        if controller is None:
            raise ValueError("A PolarisAutoDiscovery controller is required")
        if deadline_seconds is not None and (
            not isinstance(deadline_seconds, (int, float)) or deadline_seconds <= 0
        ):
            raise ValueError("deadline_seconds must be None or positive")
        for name, provider in (
            ("credential_provider", credential_provider),
            ("principal_provider", principal_provider),
            ("tenant_provider", tenant_provider),
        ):
            if provider is not None and not callable(provider):
                raise TypeError(f"{name} must be callable")
        self.controller = controller
        self.tools = tools if tools is not None else PolarisAutoDiscoveryTools(
            controller, logger=logger,
        )
        self.credential_provider = credential_provider or (lambda: "")
        self.principal_provider = principal_provider or (lambda: "")
        self.tenant_provider = tenant_provider or (lambda: "")
        self.deadline_seconds = deadline_seconds
        self.pending_ttl = float(pending_ttl)
        self.logger = logger if logger is not None else get_ai_logger("a2a")
        self._pending: dict[tuple[int, str], _PendingRun] = {}
        self._pending_lock = threading.RLock()

    # ------------------------------------------------------------------
    # Run lifecycle and tool visibility
    # ------------------------------------------------------------------

    def _provider_value(self, provider) -> str:
        try:
            value = provider()
        except Exception as error:
            self.logger.warning_throttled(
                ("auto-discovery-identity", id(self)),
                "Polaris auto discovery identity provider failed: %s", error,
            )
            return ""
        return value if isinstance(value, str) else str(value or "")

    def _pending_key(self, agent, reply_id: str) -> tuple[int, str]:
        return id(agent), reply_id

    def _purge_pending(self, now: float):
        expired = [key for key, item in self._pending.items() if item.expires_at <= now]
        for key in expired:
            self._pending.pop(key, None)

    def _store_pending(self, agent, reply_id: str, run: AutoDiscoveryRun):
        now = time.time()
        with self._pending_lock:
            self._purge_pending(now)
            while len(self._pending) >= MAX_PENDING_RECORDS:
                oldest = min(self._pending, key=lambda key: self._pending[key].expires_at)
                self._pending.pop(oldest, None)
            self._pending[self._pending_key(agent, reply_id)] = _PendingRun(
                root_task=run.root_task,
                static_matched=run.static_matched,
                chain=run.chain,
                deadline=run.deadline,
                credential=run.credential,
                principal=run.principal,
                tenant=run.tenant,
                caller_key=run.caller_key,
                fallback_attempted=run.pool._fallback_attempted,
                expires_at=now + self.pending_ttl,
            )

    def _take_pending(self, agent, reply_id: str) -> _PendingRun | None:
        if not reply_id:
            return None
        now = time.time()
        with self._pending_lock:
            self._purge_pending(now)
            key = self._pending_key(agent, reply_id)
            item = self._pending.pop(key, None)
        if item is None or item.expires_at <= now:
            return None
        return item

    @staticmethod
    def _is_resume_input(inputs) -> bool:
        return isinstance(inputs, (UserConfirmResultEvent, ExternalExecutionResultEvent))

    @staticmethod
    def _message_text(message) -> str:
        getter = getattr(message, "get_text_content", None)
        if callable(getter):
            try:
                text = getter()
            except Exception:
                text = ""
            if text:
                return text
        content = getattr(message, "content", None)
        if isinstance(content, str):
            return content
        chunks = []
        for block in content or ():
            text = getattr(block, "text", None)
            if isinstance(text, str) and text:
                chunks.append(text)
        return "\n".join(chunks)

    def _extract_root_task(self, inputs) -> str | None:
        if inputs is None:
            return None
        messages = inputs if isinstance(inputs, (list, tuple)) else [inputs]
        chunks = []
        for item in messages:
            if isinstance(item, (UserConfirmResultEvent, ExternalExecutionResultEvent,
                                 ReplyStartEvent)):
                continue
            role = getattr(item, "role", "")
            if role and role != "user":
                continue
            text = self._message_text(item)
            if text:
                chunks.append(text)
        task = "\n".join(chunks).strip()
        return task or None

    def _new_run_from_pending(self, pending: _PendingRun, agent) -> AutoDiscoveryRun | None:
        credential = self._provider_value(self.credential_provider)
        principal = self._provider_value(self.principal_provider)
        tenant = self._provider_value(self.tenant_provider)
        if ((pending.credential, pending.principal, pending.tenant)
                != (credential, principal, tenant)):
            return None
        if pending.deadline is not None and time.monotonic() >= pending.deadline:
            return None
        run = self.controller.new_run(
            pending.root_task,
            chain=pending.chain,
            credential=credential,
            principal=principal,
            tenant=tenant,
            caller_key=pending.caller_key,
            deadline=pending.deadline,
            static_matched=pending.static_matched,
            self_service=_agent_name(agent),
        )
        # Fallback is once per root reply, including across HITL resumption.
        run.pool._fallback_attempted = pending.fallback_attempted
        return run

    def _build_binding(self, agent, inputs) -> _RunBinding:
        if self._is_resume_input(inputs):
            reply_id = getattr(inputs, "reply_id", "")
            pending = self._take_pending(agent, reply_id)
            run = None if pending is None else self._new_run_from_pending(pending, agent)
            return _RunBinding(self.controller, run, agent)
        root_task = self._extract_root_task(inputs)
        if root_task is None:
            return _RunBinding(self.controller, None, agent)
        chain = get_chain_context()
        if chain is None:
            chain = new_chain_context(str(uuid.uuid4()), max_hops=self.controller.max_hops)
        deadline = None
        if self.deadline_seconds is not None:
            deadline = time.monotonic() + float(self.deadline_seconds)
        run = self.controller.new_run(
            root_task,
            chain=chain,
            credential=self._provider_value(self.credential_provider),
            principal=self._provider_value(self.principal_provider),
            tenant=self._provider_value(self.tenant_provider),
            deadline=deadline,
            self_service=_agent_name(agent),
        )
        return _RunBinding(self.controller, run, agent)

    async def on_reply(self, agent, input_kwargs, next_handler):
        binding = self._build_binding(agent, input_kwargs.get("inputs"))
        outer_token = _current_binding.set(binding)
        inner = None
        reply_id = ""
        suspended = False
        finished = False
        try:
            inner = next_handler()
            while True:
                token = _current_binding.set(binding)
                try:
                    event = await anext(inner)
                except StopAsyncIteration:
                    break
                finally:
                    _current_binding.reset(token)
                if isinstance(event, ReplyStartEvent):
                    reply_id = getattr(event, "reply_id", "") or reply_id
                elif isinstance(event, (RequireUserConfirmEvent, RequireExternalExecutionEvent)):
                    suspended = True
                yield event
            finished = True
        finally:
            if not finished and inner is not None:
                token = _current_binding.set(binding)
                try:
                    await inner.aclose()
                except Exception:
                    pass
                finally:
                    _current_binding.reset(token)
            _current_binding.reset(outer_token)
            run = binding.run
            if run is not None:
                if finished and suspended and reply_id:
                    self._store_pending(agent, reply_id, run)
                self.controller.close_run(run)

    def _tools_visible(self, agent, binding: _RunBinding | None) -> bool:
        if binding is None or binding.run is None:
            return False
        if binding.agent is not agent or binding.controller is not self.controller:
            return False
        run = binding.run
        return bool(run.active and not run.closed and not run.static_matched)

    @staticmethod
    def _schema_name(schema) -> str:
        if isinstance(schema, dict):
            function = schema.get("function")
            if isinstance(function, dict) and function.get("name"):
                return str(function["name"])
            name = schema.get("name")
            return str(name) if name else ""
        function = getattr(schema, "function", None)
        if function is not None:
            name = getattr(function, "name", None)
            if name:
                return str(name)
        return str(getattr(schema, "name", "") or "")

    async def on_model_call(self, agent, input_kwargs, next_handler):
        binding = _current_binding.get()
        tools = input_kwargs.get("tools")
        if tools is not None and not self._tools_visible(agent, binding):
            filtered = [
                item for item in tools
                if self._schema_name(item) not in DISCOVERY_TOOL_NAMES
            ]
            return await next_handler(tools=filtered)
        return await next_handler()

    def _is_our_tool(self, tool, name: str) -> bool:
        if tool is not None:
            return tool is self.tools.discover_tool or tool is self.tools.invoke_tool
        return name in DISCOVERY_TOOL_NAMES

    async def on_check_permission(self, agent, input_kwargs, next_handler):
        tool_call = input_kwargs.get("tool_call")
        tool = input_kwargs.get("tool")
        name = str(getattr(tool_call, "name", "") or getattr(tool, "name", "") or "")
        if not self._is_our_tool(tool, name):
            return await next_handler()
        binding = _current_binding.get()
        if not self._tools_visible(agent, binding):
            return PermissionDecision(
                behavior=PermissionBehavior.DENY,
                message="Polaris auto discovery tools are not available in this reply",
            )
        return await next_handler()

    def close(self):
        with self._pending_lock:
            self._pending.clear()


def create_auto_discovery_middleware(controller, **kwargs) -> PolarisAutoDiscoveryMiddleware:
    return PolarisAutoDiscoveryMiddleware(controller, **kwargs)
