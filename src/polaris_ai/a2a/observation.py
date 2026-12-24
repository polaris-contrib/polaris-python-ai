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

"""Observe A2A SendMessage requests and classify call completion."""

from __future__ import annotations

import asyncio
import contextvars
import json

import httpx
from a2a.client.interceptors import ClientCallInterceptor
from polaris.pkg.model.service import RetStatus

from polaris_ai.monitoring import is_timeout_error

_a2a_observation = contextvars.ContextVar(
    "polaris_a2a_call_observation", default=None,
)

_JSONRPC_OPERATIONS = {
    "SendMessage": "SendMessage",
    "SendStreamingMessage": "SendStreamingMessage",
    "message/send": "SendMessage",
    "message/stream": "SendStreamingMessage",
}

_TASK_STATES = {
    "submitted": "submitted",
    "working": "working",
    "completed": "completed",
    "canceled": "canceled",
    "cancelled": "canceled",
    "failed": "failed",
    "input-required": "input-required",
    "rejected": "rejected",
    "auth-required": "auth-required",
    "unspecified": "",
    "unknown": "unknown",
}


def normalize_task_state(state) -> str:
    """Normalize A2A 1.0 and 0.3 Task states to a single vocabulary."""
    if state is None:
        return ""
    if isinstance(state, int):
        try:
            from a2a.types import TaskState
            name = TaskState.Name(state)
        except Exception:
            return "unknown"
    else:
        name = getattr(state, "name", None) or str(state)
    text = str(name)
    if text.startswith("TASK_STATE_"):
        text = text[len("TASK_STATE_"):]
    text = text.strip().lower().replace("_", "-")
    if not text:
        return ""
    return _TASK_STATES.get(text, "unknown")


class A2ACallObservation:
    """Per logical SendMessage state filled by the transport and interceptor."""

    __slots__ = ("operation", "http_status", "result_kind", "task_state", "conflict")

    def __init__(self):
        self.operation = ""
        self.http_status = 0
        self.result_kind = ""
        self.task_state = ""
        self.conflict = False

    def record_operation(self, operation: str):
        if operation:
            self.operation = operation

    def record_status(self, status: int):
        self.http_status = status

    def _record_message(self):
        if self.result_kind == "message":
            self.conflict = True
        elif self.result_kind == "task" and self.task_state in (
            "completed", "failed", "rejected",
        ):
            self.conflict = True
        self.result_kind = "message"

    def _record_state(self, state):
        if self.result_kind == "message":
            self.conflict = True
            return
        self.result_kind = "task"
        normalized = normalize_task_state(state)
        if not normalized:
            return
        if self.task_state in ("completed", "failed", "rejected") \
                and normalized != self.task_state:
            self.conflict = True
        self.task_state = normalized

    def _record_task(self, task):
        if self.result_kind == "message":
            self.conflict = True
            return
        self.result_kind = "task"
        status = getattr(task, "status", None)
        self._record_state(getattr(status, "state", None))

    def observe_result(self, result):
        if result is None:
            return
        payload = None
        which = getattr(result, "WhichOneof", None)
        if callable(which):
            try:
                payload = which("payload")
            except Exception:
                payload = None
        if payload is None:
            has_field = getattr(result, "HasField", None)
            if callable(has_field):
                try:
                    if has_field("message"):
                        payload = "message"
                    elif has_field("task"):
                        payload = "task"
                except Exception:
                    payload = None
        if payload == "message":
            self._record_message()
        elif payload == "task":
            self._record_task(getattr(result, "task", None))
        elif payload == "status_update":
            update = getattr(result, "status_update", None)
            status = getattr(update, "status", None)
            self._record_state(getattr(status, "state", None))
        # artifact_update carries progress only, never a terminal result.


def classify_a2a_call(observation, error=None) -> int:
    """Classify one A2A Send round into a RetStatus value."""
    if isinstance(error, (asyncio.CancelledError, GeneratorExit)):
        return RetStatus.RetUnknown
    if error is not None:
        if is_timeout_error(error):
            return RetStatus.RetTimeout
        return RetStatus.RetFail
    if observation is None or observation.conflict:
        return RetStatus.RetFail
    if observation.result_kind == "message":
        return RetStatus.RetSuccess
    if observation.result_kind == "task":
        if observation.task_state == "completed":
            return RetStatus.RetSuccess
        if observation.task_state in ("failed", "rejected"):
            return RetStatus.RetFail
        return RetStatus.RetUnknown
    return RetStatus.RetFail


def classify_a2a_request(request) -> str | None:
    """Return the canonical operation for a Send HTTP request, else None."""
    if getattr(request, "method", "") != "POST":
        return None
    path = request.url.path.rstrip("/")
    if path.endswith("/message:send"):
        return "SendMessage"
    if path.endswith("/message:stream"):
        return "SendStreamingMessage"
    try:
        content = request.content
    except Exception:
        return None
    if not content:
        return None
    try:
        payload = json.loads(content)
    except (TypeError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    method = payload.get("method")
    if not isinstance(method, str):
        return None
    return _JSONRPC_OPERATIONS.get(method)


def bind_a2a_observation(observation):
    return _a2a_observation.set(observation)


def reset_a2a_observation(token):
    _a2a_observation.reset(token)


def current_a2a_observation():
    return _a2a_observation.get()


class A2AObservingTransport(httpx.AsyncBaseTransport):
    """Record the last actual Send POST status without changing responses."""

    def __init__(self, inner=None):
        self._inner = inner if inner is not None else httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request):
        observation = _a2a_observation.get()
        operation = classify_a2a_request(request)
        observe = observation is not None and operation is not None
        if observe:
            observation.record_operation(operation)
        try:
            response = await self._inner.handle_async_request(request)
        except BaseException:
            if observe:
                observation.record_status(0)
            raise
        if observe:
            observation.record_status(response.status_code)
        return response

    async def aclose(self):
        await self._inner.aclose()


class A2ACompletionInterceptor(ClientCallInterceptor):
    """Capture operation and result frames for the current A2A call."""

    async def before(self, args):
        observation = _a2a_observation.get()
        if observation is None:
            return
        if args.method not in ("send_message", "send_message_streaming"):
            return
        if not observation.operation:
            observation.record_operation(
                "SendMessage" if args.method == "send_message" else "SendStreamingMessage",
            )

    async def after(self, args):
        observation = _a2a_observation.get()
        if observation is None:
            return
        if args.method not in ("send_message", "send_message_streaming"):
            return
        observation.observe_result(args.result)


async def create_observed_a2a_client(card, interceptors):
    """Build an official A2A client whose HTTP stack feeds the observation."""
    from a2a.client import ClientConfig, ClientFactory

    httpx_client = httpx.AsyncClient(transport=A2AObservingTransport())
    try:
        capabilities = getattr(card, "capabilities", None)
        config = ClientConfig(
            streaming=bool(getattr(capabilities, "streaming", False)),
            polling=False,
            httpx_client=httpx_client,
            supported_protocol_bindings=["JSONRPC", "HTTP+JSON"],
        )
        client = ClientFactory(config).create(card, interceptors=list(interceptors))
    except BaseException:
        await httpx_client.aclose()
        raise
    return client, httpx_client
