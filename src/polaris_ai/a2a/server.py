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
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Lifecycle glue between an already started A2A server and Polaris."""

from __future__ import annotations

import asyncio
import copy
import inspect
import math
from dataclasses import dataclass
from typing import Literal

from polaris.api.agent_discovery import AgentDiscoveryAPI
from polaris.pkg.model.agent_discovery import DiscoverAgentInstancesRequest
from polaris.pkg.model.error import SDKError

from polaris_ai._async import await_completion

from ._card import (
    A2A_VERSION_10,
    META_A2A_VERSION,
    META_AGENT_CARD,
    META_AGENT_NAME,
    PreparedAgentCard,
    prepare_agent_card,
)
from .chain import install_chain_middleware
from .registry import RegisteredInstance, _RegistrationOutcomeUnknown


def wrap_agent_asgi_app(app, *, verify_upstream=None, require_chain: bool = False):
    """Install trusted A2A delegation-chain verification on an ASGI application.

    ``verify_upstream`` authenticates the upstream caller before chain headers
    are trusted. Receivers that continue delegating calls should install this
    middleware so missing or forged chain headers cannot reset the hop budget.
    """
    return install_chain_middleware(app, verify=verify_upstream, require=require_chain)


@dataclass(frozen=True)
class AgentCardUpdateResult:
    """Outcome of publishing a card to an existing A2A instance."""

    instance_id: str
    status: Literal["visible", "visibility_pending", "outcome_unknown"]


class PolarisA2AServerRegistration:
    """Register an A2A endpoint after its server becomes ready.

    ``server_ready`` accepts an ``asyncio.Event``, an awaitable, or a callable
    returning an awaitable. Closing the registration closes the registrar, so
    normal exceptions and cancellation unwind through the context manager and
    trigger deregistration.
    """

    def __init__(
        self,
        registrar,
        agent_card,
        transports=None,
        *,
        a2a_version: str = A2A_VERSION_10,
        server_ready=None,
    ):
        if registrar is None:
            raise ValueError("A PolarisA2ARegistrar is required")
        if agent_card is None:
            raise ValueError("An AgentCard is required")
        self._registrar = registrar
        self._agent_card = copy.deepcopy(agent_card)
        self._published: PreparedAgentCard | None = None
        self._pending: PreparedAgentCard | None = None
        self._instance: RegisteredInstance | None = None
        self._outcome_unknown = False
        self._namespace = registrar.namespace
        self._transports = None if transports is None else tuple(transports)
        self._a2a_version = a2a_version
        self._server_ready = server_ready
        self._lock = asyncio.Lock()
        self._registered = False
        self._closed = False

    @property
    def registered(self) -> bool:
        return self._registered

    async def card_modifier(self, _card):
        """Serve the last confirmed public card via A2A SDK card routes."""
        published = self._published
        if published is None:
            published = prepare_agent_card(self._agent_card, a2a_version=self._a2a_version)
        return copy.deepcopy(published.card)

    async def async_update_card(
        self, agent_card, *, verify_timeout: float = 5.0,
    ) -> AgentCardUpdateResult:
        """Publish content changes to the same instance and confirm discovery visibility.

        Retry the same card to recheck a pending publication. If Polaris did
        not acknowledge the write, the outcome stays unknown and updates on
        this registration stop because that write may still be applied.
        """
        if not math.isfinite(verify_timeout) or verify_timeout <= 0:
            raise ValueError("verify_timeout must be positive and finite")
        prepared = prepare_agent_card(agent_card, a2a_version=self._a2a_version)
        async with self._lock:
            if self._closed or self._instance is None:
                raise RuntimeError("A2A server registration is not active")
            instance_id = self._instance.instance_id
            published = self._published
            if (
                prepared.card.name != published.card.name
                or prepared.host != published.host
                or prepared.card.supported_interfaces != published.card.supported_interfaces
                or prepared.card.capabilities != published.card.capabilities
                or self._registrar.namespace != self._namespace
                or self._registrar.registration_port != self._instance.port
            ):
                raise ValueError(
                    "Card updates require the same service, instance, interfaces and capabilities",
                )
            if self._outcome_unknown:
                # A readback would be a point-in-time observation. Core does
                # not settle an earlier timed-out write for this address.
                return AgentCardUpdateResult(instance_id, "outcome_unknown")
            if self._pending is not None:
                if not await self._confirm_card(self._pending, verify_timeout):
                    return AgentCardUpdateResult(instance_id, "visibility_pending")
            if prepared.payload == self._published.payload:
                return AgentCardUpdateResult(instance_id, "visible")
            try:
                (instance,) = await self._registrar.async_register(
                    prepared.payload, self._transports, a2a_version=prepared.a2a_version,
                )
            except SDKError as error:
                if not error.result_unknown:
                    raise
                self._outcome_unknown = True
                return AgentCardUpdateResult(instance_id, "outcome_unknown")
            except _RegistrationOutcomeUnknown:
                self._outcome_unknown = True
                raise
            except asyncio.CancelledError:
                # Confirm the restored card in discovery before the next write.
                self._pending = published
                raise
            if instance.instance_id != instance_id:
                self._outcome_unknown = True
                return AgentCardUpdateResult(instance_id, "outcome_unknown")
            self._pending = prepared
            if await self._confirm_card(prepared, verify_timeout):
                return AgentCardUpdateResult(instance_id, "visible")
            return AgentCardUpdateResult(instance_id, "visibility_pending")

    async def _confirm_card(self, prepared, timeout):
        if await self._card_visible(prepared, timeout):
            self._published = prepared
            self._pending = None
            return True
        return False

    async def _card_visible(self, prepared, timeout):
        request = DiscoverAgentInstancesRequest(self._namespace, prepared.card.name)
        with AgentDiscoveryAPI(self._registrar._context) as discovery:
            try:
                async with asyncio.timeout(timeout):
                    while True:
                        try:
                            response = await discovery.async_discover_agent_instances(request)
                        except SDKError:
                            response = None
                        for instance in () if response is None else response.get_instances():
                            if (instance.get_id() != self._instance.instance_id
                                    or instance.get_version() != prepared.card.version):
                                continue
                            metadata = instance.get_metadata()
                            if (
                                metadata.get(META_AGENT_NAME) == prepared.card.name
                                and metadata.get(META_A2A_VERSION) == prepared.a2a_version
                                and metadata.get(META_AGENT_CARD) == prepared.payload
                            ):
                                return True
                        await asyncio.sleep(0.1)
            except TimeoutError:
                return False

    async def _wait_for_server(self):
        ready = self._server_ready
        if ready is None:
            return
        if isinstance(ready, asyncio.Event):
            await ready.wait()
            return
        if inspect.isawaitable(ready):
            await ready
            return
        if callable(ready):
            result = ready()
            if inspect.isawaitable(result):
                await result
            return
        raise TypeError("server_ready must be an asyncio.Event, awaitable, or callable")

    async def async_start(self):
        async with self._lock:
            if self._closed:
                raise RuntimeError("Polaris A2A server registration is closed")
            if self._registered:
                return self
            await self._wait_for_server()
            prepared = prepare_agent_card(self._agent_card, a2a_version=self._a2a_version)
            (self._instance,) = await self._registrar.async_register(
                prepared.payload,
                self._transports,
                a2a_version=self._a2a_version,
            )
            self._namespace = self._registrar.namespace
            self._published = prepared
            self._registered = True
            return self

    async def async_close(self):
        async with self._lock:
            self._closed = True
            await await_completion(self._registrar.async_close())
            if not self._registrar.registered:
                self._registered = False

    async def __aenter__(self):
        return await self.async_start()

    async def __aexit__(self, *_):
        await self.async_close()
