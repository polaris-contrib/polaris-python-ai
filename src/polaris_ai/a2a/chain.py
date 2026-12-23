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

"""A2A delegation-chain context, HTTP headers and trusted ASGI propagation."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

CHAIN_ID_HEADER = "X-Polaris-Agent-Chain-ID"
HOP_COUNT_HEADER = "X-Polaris-Agent-Hop-Count"
MAX_HOPS_HEADER = "X-Polaris-Agent-Max-Hops"
CHAIN_HEADERS = (CHAIN_ID_HEADER, HOP_COUNT_HEADER, MAX_HOPS_HEADER)
MAX_CHAIN_HOPS = 5
DEFAULT_MAX_HOPS = 3
MAX_CHAIN_ID_LENGTH = 128
SCOPE_CHAIN_KEY = "polaris_agent_chain"


class ChainHeaderError(ValueError):
    """The incoming delegation-chain headers are incomplete or malformed."""


class ChainHopLimitError(RuntimeError):
    """The delegation chain has reached its hop limit."""


@dataclass(frozen=True)
class A2AChainContext:
    """One trusted A2A Agent delegation chain."""

    chain_id: str
    hop_count: int = 0
    max_hops: int = DEFAULT_MAX_HOPS

    def validate(self):
        if (not isinstance(self.chain_id, str) or not self.chain_id
                or self.chain_id.strip() != self.chain_id):
            raise ValueError(
                "agent chain id must be non-empty and must not contain surrounding whitespace",
            )
        if len(self.chain_id) > MAX_CHAIN_ID_LENGTH:
            raise ValueError(f"agent chain id exceeds {MAX_CHAIN_ID_LENGTH} characters")
        if type(self.max_hops) is not int or not 1 <= self.max_hops <= MAX_CHAIN_HOPS:
            raise ValueError(f"agent chain max hops must be in 1..{MAX_CHAIN_HOPS}")
        if type(self.hop_count) is not int or not 0 <= self.hop_count <= self.max_hops:
            raise ValueError(
                f"agent chain hop count {self.hop_count} must be in 0..{self.max_hops}",
            )

    def headers(self) -> dict[str, str]:
        self.validate()
        return {
            CHAIN_ID_HEADER: self.chain_id,
            HOP_COUNT_HEADER: str(self.hop_count),
            MAX_HOPS_HEADER: str(self.max_hops),
        }

    def next_hop(self) -> "A2AChainContext":
        """Return the outbound chain after consuming one hop."""
        if self.hop_count >= self.max_hops:
            raise ChainHopLimitError("remote Agent hop limit reached")
        chain = A2AChainContext(
            chain_id=self.chain_id,
            hop_count=self.hop_count + 1,
            max_hops=self.max_hops,
        )
        chain.validate()
        return chain

    def tightened(self, max_allowed: int) -> "A2AChainContext":
        """Apply a stricter local limit; downstream may only tighten the budget."""
        if type(max_allowed) is not int or not 1 <= max_allowed <= MAX_CHAIN_HOPS:
            raise ValueError(f"agent chain max hops must be in 1..{MAX_CHAIN_HOPS}")
        max_hops = min(self.max_hops, max_allowed)
        chain = A2AChainContext(
            chain_id=self.chain_id,
            # An upstream chain may already sit at its own limit. Clamp instead of
            # raising so the caller reports hop_limit_exceeded instead of failing.
            hop_count=min(self.hop_count, max_hops),
            max_hops=max_hops,
        )
        chain.validate()
        return chain


def new_chain_context(chain_id: str, *, max_hops: int = DEFAULT_MAX_HOPS) -> A2AChainContext:
    chain = A2AChainContext(chain_id=chain_id, hop_count=0, max_hops=max_hops)
    chain.validate()
    return chain


def _header_values(headers) -> dict[str, list[str]]:
    """Collect header values case-insensitively from mappings or ASGI header tuples."""
    values: dict[str, list[str]] = {}

    def add(name, value):
        if isinstance(name, bytes):
            name = name.decode("latin-1")
        if isinstance(value, bytes):
            value = value.decode("latin-1")
        values.setdefault(str(name).lower(), []).append(str(value))

    if isinstance(headers, Mapping):
        for name, value in headers.items():
            if isinstance(value, (list, tuple)):
                for item in value:
                    add(name, item)
            else:
                add(name, value)
    else:
        for name, value in headers or ():
            add(name, value)
    return values


def headers_present(headers) -> bool:
    """Report whether any delegation-chain header appears in raw headers."""
    collected = _header_values(headers)
    return any(name.lower() in collected for name in CHAIN_HEADERS)


def parse_chain_headers(headers) -> tuple[A2AChainContext | None, bool]:
    """Parse a complete delegation chain from HTTP headers.

    Returns ``(None, False)`` when no chain header is present. Raises
    :class:`ChainHeaderError` for partial, duplicate or invalid headers.
    """
    collected = _header_values(headers)
    present = False
    chain_values = []
    hop_values = []
    max_values = []
    for name, target in zip(
            CHAIN_HEADERS, (chain_values, hop_values, max_values),
    ):
        current = collected.get(name.lower(), [])
        if current:
            present = True
        target.extend(current)
    if not present:
        return None, False
    for current in (chain_values, hop_values, max_values):
        if len(current) != 1 or not current[0].strip():
            raise ChainHeaderError(
                "agent chain headers must contain exactly one non-empty value",
            )
    try:
        hop_count = int(hop_values[0])
        max_hops = int(max_values[0])
    except ValueError as error:
        raise ChainHeaderError(f"invalid agent chain hop value: {error}") from error
    chain = A2AChainContext(chain_id=chain_values[0], hop_count=hop_count, max_hops=max_hops)
    try:
        chain.validate()
    except ValueError as error:
        raise ChainHeaderError(str(error)) from error
    return chain, True


def chain_headers(chain: A2AChainContext | None) -> dict[str, str]:
    """Return the HTTP headers for one chain, or an empty mapping."""
    return {} if chain is None else chain.headers()


def set_chain_headers(headers, chain: A2AChainContext):
    """Replace all case variants of the delegation headers in a mutable mapping."""
    if hasattr(headers, "items") and not isinstance(headers, dict):
        try:
            headers = dict(headers)
        except Exception:  # pragma: no cover - defensive for exotic header objects
            pass
    for name in CHAIN_HEADERS:
        for key in [key for key in list(headers.keys())
                    if str(key).lower() == name.lower()]:
            del headers[key]
    for name, value in chain.headers().items():
        headers[name] = value
    return headers


_chain_context: ContextVar[A2AChainContext | None] = ContextVar(
    "polaris_a2a_chain_context", default=None,
)


def get_chain_context() -> A2AChainContext | None:
    return _chain_context.get()


def set_chain_context(chain: A2AChainContext | None):
    return _chain_context.set(chain)


def reset_chain_context(token):
    _chain_context.reset(token)


@contextmanager
def chain_context(chain: A2AChainContext | None):
    token = _chain_context.set(chain)
    try:
        yield chain
    finally:
        _chain_context.reset(token)


def get_scope_chain(scope) -> A2AChainContext | None:
    """Read the verified chain attached to one ASGI request scope."""
    if not isinstance(scope, Mapping):
        return None
    chain = scope.get(SCOPE_CHAIN_KEY)
    if chain is not None:
        return chain
    return get_chain_context()


async def _send_text(send, status: int, message: str):
    body = message.encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [
            (b"content-type", b"text/plain; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
    })
    await send({"type": "http.response.body", "body": body})


class A2AChainMiddleware:
    """Pure ASGI middleware that verifies and propagates delegation-chain headers.

    ``verify`` authenticates the upstream caller before chain headers are
    trusted. Requests without chain headers are rejected only when ``require``
    is set; a present chain without a configured verifier is always rejected.
    """

    def __init__(self, app, *, verify=None, require: bool = False):
        if verify is not None and not callable(verify):
            raise TypeError("verify must be callable")
        self.app = app
        self.verify = verify
        self.require = bool(require)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        if self.require and self.verify is None:
            await _send_text(send, 500, "Agent delegation chain verifier is not configured")
            return
        if self.verify is not None:
            try:
                outcome = self.verify(scope)
                if inspect.isawaitable(outcome):
                    await outcome
            except Exception:
                await _send_text(send, 401, "unauthorized Agent delegation chain")
                return
        raw_headers = scope.get("headers") or ()
        present = headers_present(raw_headers)
        if self.verify is None and present:
            await _send_text(send, 401, "unverified Agent delegation chain")
            return
        try:
            chain, found = parse_chain_headers(raw_headers)
        except ChainHeaderError:
            await _send_text(send, 400, "invalid Agent delegation chain")
            return
        if not found:
            if self.require:
                await _send_text(send, 400, "missing Agent delegation chain")
                return
            await self.app(scope, receive, send)
            return
        scoped = dict(scope)
        scoped[SCOPE_CHAIN_KEY] = chain
        token = _chain_context.set(chain)
        try:
            await self.app(scoped, receive, send)
        finally:
            _chain_context.reset(token)


def install_chain_middleware(app, *, verify=None, require: bool = False):
    """Wrap an ASGI application with delegation-chain verification and propagation."""
    return A2AChainMiddleware(app, verify=verify, require=require)
