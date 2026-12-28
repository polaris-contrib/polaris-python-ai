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

"""Sticky AgentCard resolution using public Polaris discovery APIs."""

from __future__ import annotations

import asyncio
import copy
import time
from dataclasses import dataclass, field, replace
from threading import RLock

from a2a.types import AgentCard, AgentInterface
from polaris.api.consumer import ConsumerAPI
from polaris.pkg.model.core import EventType, ServiceEventKey
from polaris.pkg.model.error import ErrorCode, SDKError
from polaris.pkg.model.service import GetHealthyInstancesRequest

from polaris_ai._async import await_completion
from polaris_ai.log import get_ai_logger
from polaris_ai.metrics import get_ai_metrics

from ._card import (
    A2A_VERSION_10,
    META_A2A_VERSION,
    META_AGENT_CARD,
    META_AGENT_NAME,
    normalize_ip_address,
    prepare_agent_card,
)

CONSUMER_BINDINGS = ("JSONRPC", "HTTP+JSON")
DEFAULT_FALLBACK_TTL = 30.0
DEFAULT_MAX_CALLERS = 1024
_FALLBACK_ERROR_CODES = frozenset({
    ErrorCode.ErrCodeAPITimeoutError,
    ErrorCode.ErrCodeServerError,
    ErrorCode.ErrCodeNetworkError,
})


class AgentCardNotFoundError(LookupError):
    """Discovery succeeded but no healthy instance supplied a usable matching AgentCard."""


class UnsupportedProtocolBindingError(ValueError):
    """The requested protocol binding cannot be used by the A2A client."""


def normalize_protocol_binding(value: str) -> str:
    """Return the canonical consumer binding, or an empty string for auto selection."""
    binding = (value or "").strip()
    if not binding:
        return ""
    for candidate in CONSUMER_BINDINGS:
        if binding.upper() == candidate:
            return candidate
    raise UnsupportedProtocolBindingError(
        f"Unsupported A2A protocol binding {binding!r}; "
        f"supported bindings are {CONSUMER_BINDINGS}"
    )


def _consumable_protocol_version(value: str, a2a_version: str) -> bool:
    version = (value or "").strip()
    if not version:
        # A 1.0 card may omit the per-interface wire version. A 0.3 card
        # does not provide that guarantee.
        return a2a_version == A2A_VERSION_10
    parts = version.split(".")
    if len(parts) not in (2, 3):
        return False
    try:
        major, minor = int(parts[0]), int(parts[1])
        if len(parts) == 3:
            int(parts[2])
    except ValueError:
        return False
    return (major, minor) in ((1, 0), (0, 3))


def select_interface(
    card: AgentCard,
    a2a_version: str,
    protocol_binding: str = "",
) -> AgentInterface:
    """Return the first interface the fixed A2A client can call."""
    binding = normalize_protocol_binding(protocol_binding)
    for item in card.supported_interfaces:
        item_binding = item.protocol_binding.strip().upper()
        if item_binding not in CONSUMER_BINDINGS:
            continue
        if binding and item_binding != binding:
            continue
        if _consumable_protocol_version(item.protocol_version, a2a_version):
            if item.protocol_binding == item_binding:
                return item
            # The native client factory compares the binding exactly, so the
            # client view must use the canonical spelling. The registered
            # card payload is left untouched.
            canonical = copy.deepcopy(item)
            canonical.protocol_binding = item_binding
            return canonical
    if binding:
        raise AgentCardNotFoundError(
            f"No {binding} interface is consumable for {card.name!r}"
        )
    raise AgentCardNotFoundError(f"No consumable interface for {card.name!r}")


@dataclass(frozen=True)
class ResolvedAgentCard:
    """One validated instance-level card and the interface selected for a caller."""

    instance_id: str
    host: str
    port: int
    version: str
    card: AgentCard
    card_json: str
    a2a_version: str
    interface: AgentInterface

    @property
    def endpoint(self) -> str:
        return self.interface.url

    @property
    def protocol_binding(self) -> str:
        return self.interface.protocol_binding

    @property
    def protocol_version(self) -> str:
        return self.interface.protocol_version

    @property
    def tenant(self) -> str:
        return self.interface.tenant

    @property
    def key(self) -> str:
        """Identity used to decide whether an existing client can be reused."""
        return "\n".join((
            self.instance_id,
            self.endpoint,
            self.card_json,
            self.protocol_binding,
            self.protocol_version,
            self.tenant,
        ))

    def client_card(self) -> AgentCard:
        """Return a card view that pins the client to the selected interface."""
        card = copy.deepcopy(self.card)
        del card.supported_interfaces[:]
        card.supported_interfaces.append(copy.deepcopy(self.interface))
        return card

    def copy(self) -> "ResolvedAgentCard":
        return replace(
            self,
            card=copy.deepcopy(self.card),
            interface=copy.deepcopy(self.interface),
        )


@dataclass
class _CallerState:
    instance_id: str
    last_used: float


@dataclass
class _AgentState:
    sequence: int = 0
    committed: int = 0
    callers: dict[str, _CallerState] = field(default_factory=dict)
    agents: dict[str, ResolvedAgentCard] = field(default_factory=dict)
    observed_at: dict[str, float] = field(default_factory=dict)
    pending: dict[str, set[int]] = field(default_factory=dict)


class PolarisA2AResolver:
    """Resolve native AgentCards with per-caller, per-binding sticky state.

    State is keyed by ``(protocol binding, agent name)`` and each caller keeps
    its own selected instance. A successful discovery replaces the candidate
    snapshot; a successful empty or invalid result clears the affected state.
    Only transient discovery failures may reuse a card observed within
    ``fallback_ttl`` seconds, and a fallback hit never renews that age.
    """

    def __init__(
        self,
        sdk_context,
        namespace: str = "default",
        *,
        timeout: int = 0,
        fallback_ttl: float = DEFAULT_FALLBACK_TTL,
        max_callers: int = DEFAULT_MAX_CALLERS,
        logger=None,
        metrics=None,
    ):
        if sdk_context is None or sdk_context.is_destroy():
            raise ValueError("An active SDKContext is required")
        if type(timeout) is not int or timeout < 0:
            raise ValueError("timeout must be a nonnegative integer")
        if not isinstance(fallback_ttl, (int, float)) or fallback_ttl < 0:
            raise ValueError("fallback_ttl must be nonnegative")
        if type(max_callers) is not int or max_callers <= 0:
            raise ValueError("max_callers must be a positive integer")
        self.namespace = namespace.strip() or "default"
        self.timeout = timeout
        self.fallback_ttl = float(fallback_ttl)
        self.max_callers = max_callers
        self.logger = logger if logger is not None else get_ai_logger("a2a")
        self.metrics = metrics if metrics is not None else get_ai_metrics()
        self._context = sdk_context
        self._consumer = ConsumerAPI(sdk_context)
        self._states: dict[tuple[str, str], _AgentState] = {}
        self._lock = RLock()
        self._closed = False

    def _check_open(self):
        if self._closed or self._context.is_destroy():
            raise RuntimeError("A2A resolver or SDKContext is closed")

    @staticmethod
    def _caller(caller_key: str) -> str:
        if not isinstance(caller_key, str):
            raise ValueError("caller_key must be a string")
        return caller_key.strip() or "default"

    def resolve(
        self,
        agent_name: str,
        *,
        caller_key: str = "",
        protocol_binding: str = "",
        exclude: frozenset[str] | set[str] = frozenset(),
    ) -> AgentCard:
        """Return a copy of the selected card for ``agent_name``."""
        resolved = self.resolve_card(
            agent_name,
            caller_key=caller_key,
            protocol_binding=protocol_binding,
            exclude=exclude,
        )
        if normalize_protocol_binding(protocol_binding):
            return resolved.client_card()
        return resolved.card

    def resolve_card(
        self,
        agent_name: str,
        *,
        caller_key: str = "",
        protocol_binding: str = "",
        exclude: frozenset[str] | set[str] = frozenset(),
    ) -> ResolvedAgentCard:
        """Resolve one instance-level card and the interface selected for this caller."""
        if not isinstance(agent_name, str) or not agent_name.strip():
            raise ValueError("agent_name is required")
        agent_name = agent_name.strip()
        binding = normalize_protocol_binding(protocol_binding)
        caller = self._caller(caller_key)
        excluded = frozenset(exclude)
        key = (binding, agent_name)

        with self._lock:
            self._check_open()
            state = self._states.setdefault(key, _AgentState())
            state.sequence += 1
            sequence = state.sequence
            state.pending.setdefault(caller, set()).add(sequence)
        try:
            return self._resolve_snapshot(key, state, caller, excluded, sequence)
        finally:
            with self._lock:
                pending = state.pending.get(caller)
                if pending is not None:
                    pending.discard(sequence)
                    if not pending:
                        del state.pending[caller]
                self._prune_state(key, state)

    def _resolve_snapshot(self, key, state, caller, excluded, sequence) -> ResolvedAgentCard:
        binding, agent_name = key
        self.logger.debug(
            "Resolving A2A agent: namespace=%s service=%s binding=%s caller=%s",
            self.namespace, agent_name, binding or "<any>", caller,
        )
        try:
            response = self._consumer.get_healthy_instances(GetHealthyInstancesRequest(
                namespace=self.namespace, service=agent_name, timeout=self.timeout,
                exclude_offline_service=True,
            ))
            available = self._candidates(agent_name, binding, response)
            loaded_from_file = bool(response is not None and response.is_loaded_from_file())
        except Exception as error:
            self.metrics.inc(
                "a2a_discovery_total",
                namespace=self.namespace, service=agent_name,
                binding=binding or "<any>", reason="error",
            )
            return self._fallback(key, state, sequence, caller, excluded, error)

        self.metrics.inc(
            "a2a_discovery_total",
            namespace=self.namespace, service=agent_name,
            binding=binding or "<any>", reason="ok",
        )
        now = time.monotonic()
        if loaded_from_file:
            self.logger.debug(
                "A2A discovery served from the local cache: namespace=%s service=%s binding=%s",
                self.namespace, agent_name, binding or "<any>",
            )
        confirmed_at = self._remote_observed_at(agent_name, now)
        with self._lock:
            self._check_open()
            if not self._is_pending(key, state, caller, sequence):
                raise AgentCardNotFoundError(
                    f"Resolution of {self.namespace}/{agent_name} was superseded"
                )
            sticky = state.callers.get(caller)
            if sequence >= state.committed:
                if not available:
                    del self._states[key]
                    raise AgentCardNotFoundError(
                        f"No usable AgentCard for {self.namespace}/{agent_name}"
                    )
                self._commit_snapshot(state, sequence, available, confirmed_at)
            # Even when this caller excluded every instance, the shared
            # snapshot must reflect the current discovery result.
            candidates = []
            expired = []
            for item in state.agents.values():
                if item.instance_id in excluded:
                    continue
                observed = state.observed_at.get(item.instance_id)
                if observed is not None and now - observed > self.fallback_ttl:
                    expired.append((item, now - observed))
                    continue
                candidates.append(item)
            if expired:
                self.metrics.inc(
                    "a2a_fallback_expired_total",
                    namespace=self.namespace, service=agent_name,
                    binding=binding or "<any>",
                )
            if not candidates and expired:
                oldest = max(age for _, age in expired)
                self._remove_caller(key, state, caller)
                raise AgentCardNotFoundError(
                    f"Cached AgentCard for {self.namespace}/{agent_name} expired "
                    f"after {oldest:.1f}s"
                )
            if not candidates:
                raise AgentCardNotFoundError(
                    f"Every AgentCard for {self.namespace}/{agent_name} was excluded"
                )
            selected = self._select(state, caller, candidates)
            self._evict_caller(state, caller)
            state.callers[caller] = _CallerState(
                instance_id=selected.instance_id,
                last_used=now,
            )
            if sticky is not None and sticky.instance_id != selected.instance_id:
                self.metrics.inc(
                    "a2a_instance_switch_total",
                    namespace=self.namespace, service=agent_name,
                    binding=binding or "<any>",
                )
                self.logger.info(
                    "Switched A2A agent %s/%s from instance %s to %s",
                    self.namespace, agent_name, sticky.instance_id, selected.instance_id,
                )
            else:
                self.logger.debug(
                    "Selected A2A instance: service=%s host=%s port=%s instance=%s",
                    agent_name, selected.host, selected.port, selected.instance_id,
                )
            return selected.copy()

    @staticmethod
    def _commit_snapshot(state, sequence, available, confirmed_at):
        agents = {item.instance_id: item for item in available}
        if confirmed_at is None:
            # A readable Core memory snapshot is not a new remote observation.
            # Only the exact instance/card previously confirmed online keeps
            # its age; disk and stale snapshots cannot renew fallback TTL.
            state.observed_at = {
                instance_id: observed
                for instance_id, observed in state.observed_at.items()
                if instance_id in agents and state.agents[instance_id] == agents[instance_id]
            }
        else:
            state.observed_at = dict.fromkeys(agents, confirmed_at)
        state.agents = agents
        state.callers = {
            caller: selection for caller, selection in state.callers.items()
            if selection.instance_id in agents
        }
        state.committed = sequence

    def _remote_observed_at(self, agent_name: str, now: float) -> float | None:
        """Map Core's last successful remote confirmation to this resolver's clock."""
        try:
            task = self._context.get_engine().update_task_set.get(
                ServiceEventKey(self.namespace, agent_name, EventType.Instance)
            )
        except (AttributeError, TypeError):
            return None
        if task is None or not getattr(getattr(task, "cache_obj", None), "remote_updated", False):
            return None
        updated_at = getattr(task, "last_update_time", 0)
        if isinstance(updated_at, bool) or not isinstance(updated_at, (int, float)):
            return None
        if updated_at <= 0:
            return None
        age = max(0.0, time.time() - updated_at / 1000)
        return now - age

    def _candidates(self, agent_name, binding, response):
        instances = [] if response is None else response.get_instances()
        self.logger.debug(
            "Discovered A2A candidates: namespace=%s service=%s count=%d",
            self.namespace, agent_name, len(instances),
        )
        available = []
        rejected = 0
        for instance in instances:
            if not instance.is_healthy() or instance.is_isolated():
                continue
            try:
                resolved = self._resolve_instance(agent_name, binding, instance)
            except (ValueError, TypeError, LookupError) as error:
                rejected += 1
                self.metrics.inc(
                    "a2a_invalid_instance_total",
                    namespace=self.namespace, service=agent_name,
                    reason=type(error).__name__,
                )
                self.logger.warning_throttled(
                    ("invalid-card", agent_name, instance.get_id()),
                    "Skipping unusable A2A instance %s for %s: %s",
                    instance.get_id(), agent_name, error,
                )
            else:
                if resolved is None:
                    continue
                available.append(resolved)
        if not available and rejected:
            self.logger.debug(
                "All A2A candidates were rejected: service=%s reasons=%d",
                agent_name, rejected,
            )
        return sorted(available, key=lambda item: item.instance_id)

    def _resolve_instance(
        self,
        agent_name: str,
        binding: str,
        instance,
    ) -> ResolvedAgentCard | None:
        metadata = instance.get_metadata()
        if metadata.get(META_AGENT_NAME, "") != agent_name:
            raise ValueError(
                f"metadata {META_AGENT_NAME} is "
                f"{metadata.get(META_AGENT_NAME, '')!r}, expected {agent_name!r}"
            )
        if instance.get_service() and instance.get_service() != agent_name:
            raise ValueError(
                f"instance service is {instance.get_service()!r}, expected {agent_name!r}"
            )
        if META_AGENT_CARD not in metadata and META_A2A_VERSION not in metadata:
            return None
        payload = metadata.get(META_AGENT_CARD, "")
        prepared = prepare_agent_card(
            payload,
            a2a_version=metadata.get(META_A2A_VERSION, ""),
        )
        card = prepared.card
        if card.name != agent_name:
            raise ValueError(f"AgentCard name is {card.name!r}, expected {agent_name!r}")
        instance_host = normalize_ip_address(instance.get_host())
        if prepared.host != instance_host:
            raise ValueError(
                f"AgentCard interface host {prepared.host} does not match instance {instance_host}"
            )
        if instance.get_version() != card.version:
            raise ValueError(
                f"AgentCard version {card.version} does not match instance version "
                f"{instance.get_version()}"
            )
        interface = select_interface(card, prepared.a2a_version, binding)
        if not interface.url.strip():
            raise ValueError("AgentCard interface URL is required")
        return ResolvedAgentCard(
            instance_id=instance.get_id(),
            host=instance.get_host(),
            port=instance.get_port(),
            version=instance.get_version(),
            card=card,
            card_json=payload,
            a2a_version=prepared.a2a_version,
            interface=interface,
        )

    @staticmethod
    def _select(state: _AgentState, caller: str, candidates: list[ResolvedAgentCard]):
        sticky = state.callers.get(caller)
        if sticky is not None:
            for candidate in candidates:
                if candidate.instance_id == sticky.instance_id:
                    return candidate
        return candidates[_stable_index(caller, len(candidates))]

    def _evict_caller(self, state: _AgentState, caller: str):
        """Bound the total caller entries and drop the least recently used one."""
        if caller in state.callers:
            return
        while sum(len(item.callers) for item in self._states.values()) >= self.max_callers:
            oldest_key = None
            oldest_state = None
            oldest = None
            for item_key, item in self._states.items():
                for name, value in item.callers.items():
                    if oldest is None or value.last_used < oldest.last_used:
                        oldest_key, oldest_state, oldest = item_key, item, value
            if oldest_state is None or oldest is None:
                return
            for name, value in list(oldest_state.callers.items()):
                if value is oldest:
                    self._remove_caller(oldest_key, oldest_state, name)
                    break

    def _remove_caller(
        self,
        key: tuple[str, str],
        state: _AgentState,
        caller: str,
    ):
        """Forget one caller, pruning the state when nobody needs it."""
        state.callers.pop(caller, None)
        # Revoke only requests already in flight. No invalidation record is
        # needed after those requests finish.
        state.pending.pop(caller, None)
        self._prune_state(key, state)

    def _prune_state(self, key, state):
        if not state.callers and not state.pending and self._states.get(key) is state:
            del self._states[key]

    def _is_pending(self, key, state, caller, sequence) -> bool:
        return self._states.get(key) is state and sequence in state.pending.get(caller, ())

    def _fallback(
        self,
        key: tuple[str, str],
        state: _AgentState,
        sequence: int,
        caller: str,
        excluded: frozenset[str],
        error: BaseException,
    ) -> ResolvedAgentCard:
        with self._lock:
            self._check_open()
            if not self._is_pending(key, state, caller, sequence):
                raise error
            if not self._is_fallback_error(error):
                if sequence >= state.committed:
                    del self._states[key]
                raise error
            selection = state.callers.get(caller)
            if selection is None:
                raise error
            observed = state.observed_at.get(selection.instance_id)
            if observed is None:
                self._remove_caller(key, state, caller)
                raise AgentCardNotFoundError(
                    f"Cached AgentCard for {self.namespace}/{key[1]} has not been observed online"
                ) from error
            now = time.monotonic()
            age = now - observed
            if age > self.fallback_ttl:
                self.metrics.inc(
                    "a2a_fallback_expired_total",
                    namespace=self.namespace, service=key[1],
                    binding=key[0] or "<any>",
                )
                self._remove_caller(key, state, caller)
                raise AgentCardNotFoundError(
                    f"Cached AgentCard for {self.namespace}/{key[1]} expired "
                    f"after {age:.1f}s"
                ) from error
            fallback = state.agents.get(selection.instance_id)
            if fallback is None:
                raise error
            if fallback.instance_id in excluded:
                # The caller excluded this instance after a failure; a
                # fallback must not hand it back.
                raise AgentCardNotFoundError(
                    f"Cached AgentCard for {self.namespace}/{key[1]} was excluded"
                ) from error
            selection.last_used = now
            self.metrics.inc(
                "a2a_fallback_total",
                namespace=self.namespace, service=key[1],
                binding=key[0] or "<any>",
            )
            self.logger.warning_throttled(
                ("fallback", key[1], caller),
                "Failed to refresh agent %s for caller %s; reusing instance %s "
                "observed %.1fs ago",
                key[1], caller, selection.instance_id, age,
            )
            return fallback.copy()

    @staticmethod
    def _is_fallback_error(error: BaseException) -> bool:
        if isinstance(error, SDKError):
            return error.err_code in _FALLBACK_ERROR_CODES
        return isinstance(error, (TimeoutError, OSError))

    async def async_resolve(
        self,
        agent_name: str,
        *,
        caller_key: str = "",
        protocol_binding: str = "",
        exclude: frozenset[str] | set[str] = frozenset(),
    ) -> AgentCard:
        resolved = await self.async_resolve_card(
            agent_name,
            caller_key=caller_key,
            protocol_binding=protocol_binding,
            exclude=exclude,
        )
        if normalize_protocol_binding(protocol_binding):
            return resolved.client_card()
        return resolved.card

    async def async_resolve_card(self, agent_name: str, **kwargs) -> ResolvedAgentCard:
        return await await_completion(asyncio.to_thread(
            self.resolve_card, agent_name, **kwargs,
        ))

    def invalidate(
        self,
        agent_name: str,
        *,
        caller_key: str | None = None,
        protocol_binding: str = "",
    ):
        """Drop one caller's selection, or the whole Agent state for a binding."""
        binding = normalize_protocol_binding(protocol_binding)
        with self._lock:
            if caller_key is None:
                for key in list(self._states):
                    if key[1] == agent_name and (not binding or key[0] == binding):
                        self._states.pop(key, None)
                self.logger.debug(
                    "Invalidating A2A agent state: service=%s binding=%s",
                    agent_name, binding or "<all>",
                )
                return
            caller = self._caller(caller_key)
            for key in list(self._states):
                if key[1] != agent_name or (binding and key[0] != binding):
                    continue
                state = self._states[key]
                self._remove_caller(key, state, caller)
            self.logger.debug(
                "Invalidating A2A caller state: service=%s caller=%s binding=%s",
                agent_name, caller, binding or "<all>",
            )

    def forget_caller(self, caller_key: str):
        """Drop one caller's selection across every Agent and binding."""
        caller = self._caller(caller_key)
        with self._lock:
            for key, state in list(self._states.items()):
                self._remove_caller(key, state, caller)

    def invalidate_all(self):
        with self._lock:
            self.logger.debug("Invalidating all A2A cards: count=%d", len(self._states))
            self._states.clear()

    @property
    def consumer(self):
        return self._consumer

    def selected_endpoint(
        self,
        agent_name: str,
        *,
        caller_key: str = "",
        protocol_binding: str = "",
    ):
        """Return the sticky registration identity for an already-resolved Agent."""
        binding = normalize_protocol_binding(protocol_binding)
        caller = self._caller(caller_key)
        with self._lock:
            state = self._states.get((binding, agent_name))
            if state is None:
                return None
            current = state.callers.get(caller)
            agent = None if current is None else state.agents.get(current.instance_id)
            return None if agent is None else (agent.host, agent.port)

    def close(self):
        """Clear local cards while leaving the borrowed context available."""
        with self._lock:
            self._closed = True
            self.logger.debug("Closing A2A resolver: cached=%d", len(self._states))
            self._states.clear()

    async def async_close(self):
        await await_completion(asyncio.to_thread(self.close))

    def __enter__(self):
        self._check_open()
        return self

    def __exit__(self, *_):
        self.close()

    async def __aenter__(self):
        self._check_open()
        return self

    async def __aexit__(self, *_):
        await self.async_close()


def _stable_index(key: str, count: int) -> int:
    """FNV-1a over the caller key, matching the Go resolver's distribution."""
    if count <= 1:
        return 0
    hashed = 0xCBF29CE484222325
    for byte in key.encode("utf-8"):
        hashed ^= byte
        hashed = (hashed * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return hashed % count
