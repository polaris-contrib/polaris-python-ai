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

"""Framework-independent AI Agent auto discovery, ranking, candidates and invocation."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from threading import RLock

import httpx
from polaris.pkg.model.agent_discovery import (
    MAX_AGENT_CATALOG_SERVICES,
    DiscoverAgentInstancesRequest,
    GetAgentServicesRequest,
)
from polaris.pkg.model.error import ErrorCode, SDKError, ServerCode
from polaris.pkg.model.service import InstanceType, RetStatus

from polaris_ai._async import await_completion
from polaris_ai.a2a.chain import (
    CHAIN_HEADERS,
    A2AChainContext,
    ChainHopLimitError,
)
from polaris_ai.a2a.observation import (
    A2ACallObservation,
    classify_a2a_call,
    classify_a2a_request,
)
from polaris_ai.a2a.resolver import (
    PolarisA2AResolver,
    ResolvedAgentCard,
    _stable_index,
    normalize_protocol_binding,
)
from polaris_ai.log import get_ai_logger
from polaris_ai.metrics import get_ai_metrics
from polaris_ai.monitoring import ret_code_for_status

DISCOVER_AGENTS_TOOL_NAME = "discover_agents"
INVOKE_AGENT_TOOL_NAME = "invoke_agent"

DEFAULT_TOP_K = 5
MAX_TOP_K = 10
MAX_QUERY_CHARS = 4096
MAX_TASK_CHARS = 65536
MAX_CANDIDATE_NAME_CHARS = 256
MAX_DESCRIPTION_CHARS = 1024
MAX_SKILLS_PER_CANDIDATE = 20
MAX_SKILL_ID_CHARS = 256
MAX_SKILL_NAME_CHARS = 256
MAX_SKILL_DESCRIPTION_CHARS = 512
MAX_SKILL_TAGS = 16
MAX_SKILL_TAG_CHARS = 64
MAX_QUERY_TOKENS = 64
MAX_QUERY_BIGRAMS = 128
MAX_RESULT_TEXT_BYTES = 128 * 1024
MAX_TASK_ID_CHARS = 256
MAX_A2A_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_INVOCATION_TIMEOUT_SECONDS = 30.0

META_PUBLIC_DESCRIPTION = "ai-agent-description"
META_PUBLIC_CARD_URL = "ai-agent-card-url"
META_PUBLIC_SKILLS = "ai-agent-skills"
META_PUBLIC_PROTOCOLS = "ai-agent-protocols"
PUSH_EMPTY_PROTECTION_METADATA = "internal-empty-protection"

REASON_NO_ELIGIBLE_MATCH = "no_eligible_match"
REASON_DISCOVERY_UNAVAILABLE = "discovery_unavailable"
REASON_PERMISSION_DENIED = "permission_denied"
REASON_INVALID_CATALOG = "invalid_catalog"
REASON_RATE_LIMITED = "rate_limited"
REASON_INVALID_REQUEST = "invalid_request"
REASON_DISCOVERY_CLOSED = "discovery_closed"
REASON_DISCOVERY_UNSUPPORTED = "discovery_unsupported"
REASON_DISCOVERY_TIMEOUT = "discovery_timeout"
REASON_CATALOG_TOO_LARGE = "catalog_too_large"
REASON_STATIC_FALLBACK = "static_fallback"
REASON_SEARCH_SUPERSEDED = "search_superseded"

_TEMPORARY_REASONS = frozenset({
    REASON_DISCOVERY_UNAVAILABLE,
    REASON_DISCOVERY_TIMEOUT,
    REASON_DISCOVERY_UNSUPPORTED,
})
_FALLBACK_REASONS = frozenset({
    REASON_DISCOVERY_UNAVAILABLE,
    REASON_DISCOVERY_TIMEOUT,
    REASON_DISCOVERY_UNSUPPORTED,
})

STATUS_COMPLETED = "completed"
STATUS_INPUT_REQUIRED = "input_required"
STATUS_AUTH_REQUIRED = "auth_required"
STATUS_PENDING = "pending"
STATUS_FAILED = "failed"
STATUS_CANDIDATE_EXPIRED = "candidate_expired"
STATUS_CANDIDATE_UNAUTHORIZED = "candidate_unauthorized"
STATUS_CANDIDATE_UNAVAILABLE = "candidate_unavailable"
STATUS_REVALIDATION_FAILED = "revalidation_failed"
STATUS_HOP_LIMIT_EXCEEDED = "hop_limit_exceeded"
STATUS_REQUEST_REJECTED = "request_rejected"
STATUS_INVOCATION_FAILED = "invocation_failed"


class CatalogUnavailableError(LookupError):
    """No usable catalog response could be obtained."""


class ResponseTooLargeError(RuntimeError):
    """The remote A2A response exceeded the bounded read limit."""


class _AdmissionDenied(Exception):
    def __init__(self, status: str, message: str = ""):
        super().__init__(message or status)
        self.status = status


@dataclass(frozen=True)
class AgentSkillSummary:
    """Bounded Skill information exposed to the model."""

    id: str = ""
    name: str = ""
    description: str = ""
    tags: tuple[str, ...] = ()

    def to_model_dict(self) -> dict:
        item = {"id": self.id, "name": self.name}
        if self.description:
            item["description"] = self.description
        if self.tags:
            item["tags"] = list(self.tags)
        return item


@dataclass(frozen=True)
class AgentCandidate:
    """One immutable candidate stored for a coordinator run."""

    candidate_id: str
    namespace: str
    service: str
    description: str = ""
    skills: tuple[AgentSkillSummary, ...] = ()
    agent_card_url: str | None = None

    def to_model_dict(self) -> dict:
        item = {
            "candidate_id": self.candidate_id,
            "name": self.service,
            "skills": [skill.to_model_dict() for skill in self.skills],
        }
        if self.description:
            item["description"] = self.description
        if self.agent_card_url:
            item["agentCardUrl"] = self.agent_card_url
        return item


@dataclass(frozen=True)
class StaticAgentTarget:
    """One statically configured fallback Agent selected by the application."""

    namespace: str
    service: str


@dataclass(frozen=True)
class InvocationResult:
    """Bounded result of one remote Agent invocation."""

    candidate_id: str = ""
    status: str = STATUS_FAILED
    reason: str = ""
    text: str = ""
    task_id: str = ""
    message: str = ""

    def to_output(self) -> dict:
        output = {"status": self.status}
        if self.candidate_id:
            output["candidate_id"] = self.candidate_id
        if self.reason:
            output["reason"] = self.reason
        if self.text:
            output["text"] = self.text
        if self.task_id:
            output["task_id"] = self.task_id
        if self.message:
            output["message"] = self.message
        return output


@dataclass(frozen=True)
class DiscoverResult:
    """Result of one discover_agents call."""

    candidates: tuple[AgentCandidate, ...] = ()
    reason: str = ""
    fallback: InvocationResult | None = None
    internal_reason: str = ""

    def to_output(self) -> dict:
        output = {"candidates": [item.to_model_dict() for item in self.candidates]}
        if self.reason:
            output["reason"] = self.reason
        if self.fallback is not None:
            output["fallback"] = self.fallback.to_output()
        return output


@dataclass(frozen=True)
class _CatalogService:
    namespace: str
    name: str
    description: str = ""
    skills: tuple[AgentSkillSummary, ...] = ()
    tags: tuple[str, ...] = ()
    agent_card_url: str = ""
    supports_a2a: bool = True


@dataclass(frozen=True)
class _QueryFeatures:
    normalized: str
    tokens: tuple[str, ...]
    bigrams: tuple[str, ...]


class _CandidateSearch:
    """One search generation; replaced as soon as a new search begins."""

    def __init__(self):
        self.candidates: dict[str, AgentCandidate] = {}
        self.credential = ()
        self.hit = False


class CandidatePool:
    """Per-run candidate state with immediate invalidation on a new search."""

    def __init__(self):
        self._lock = RLock()
        self._search: _CandidateSearch | None = None
        self._fallback_attempted = False

    def begin(self) -> _CandidateSearch:
        with self._lock:
            self._search = _CandidateSearch()
            return self._search

    def commit(self, search: _CandidateSearch, candidates: Sequence[AgentCandidate], credential) -> bool:
        with self._lock:
            if self._search is not search:
                return False
            search.candidates = {item.candidate_id: item for item in candidates}
            search.credential = credential
            return True

    def lookup(self, candidate_id: str) -> tuple[AgentCandidate | None, _CandidateSearch | None]:
        with self._lock:
            if self._search is None:
                return None, None
            return self._search.candidates.get(candidate_id), self._search

    def current(self, search: _CandidateSearch | None) -> bool:
        with self._lock:
            return search is not None and search is self._search

    def can_fallback(self, search: _CandidateSearch) -> bool:
        with self._lock:
            return self._search is search and not self._fallback_attempted

    def admit_fallback(self, search: _CandidateSearch) -> bool:
        with self._lock:
            if self._search is not search or self._fallback_attempted:
                return False
            self._fallback_attempted = True
            return True

    def mark_hit(self, search: _CandidateSearch):
        with self._lock:
            if self._search is search:
                search.hit = True

    def invalidate(self):
        with self._lock:
            self._search = None

    def clear(self):
        with self._lock:
            self._search = None
            self._fallback_attempted = False


class AutoDiscoveryRun:
    """State for one coordinator reply execution section."""

    def __init__(
        self,
        namespace: str,
        root_task: str,
        *,
        chain: A2AChainContext,
        credential: str = "",
        principal: str = "",
        tenant: str = "",
        caller_key: str = "",
        deadline: float | None = None,
        static_matched: bool = False,
        self_service: str = "",
        credential_validator: Callable[[tuple[str, str, str]], bool] | None = None,
    ):
        self.run_id = str(uuid.uuid4())
        self.namespace = namespace
        self.root_task = root_task
        self.chain = chain
        self.credential = credential
        self._credential_validator = credential_validator
        self.principal = principal
        self.tenant = tenant
        self.caller_key = caller_key or self.run_id
        self.deadline = deadline
        self.static_matched = static_matched
        self.self_service = self_service
        self.pool = CandidatePool()
        self.active = True
        self.closed = False

    def credential_key(self):
        return (self.credential, self.principal, self.tenant)

    def credentials_current(self) -> bool:
        validator = self._credential_validator
        if validator is None or validator(self.credential_key()):
            return True
        self.close()
        return False

    def invalidate_candidates(self):
        self.pool.invalidate()

    def close(self):
        self.active = False
        self.closed = True
        self._credential_validator = None
        self.pool.clear()


def credential_fingerprint(token: str) -> str:
    """Hash a connector token so candidates never bind to the raw credential."""
    if not isinstance(token, str):
        token = ""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def catalog_error_reason(error: BaseException) -> str:
    """Map one Core discovery error to an adapter reason code."""
    if isinstance(error, asyncio.TimeoutError) or isinstance(error, TimeoutError):
        return REASON_DISCOVERY_TIMEOUT
    if isinstance(error, CatalogUnavailableError):
        return REASON_DISCOVERY_UNAVAILABLE
    if not isinstance(error, SDKError):
        return REASON_DISCOVERY_UNAVAILABLE
    code = error.err_code
    if code == ErrorCode.ErrCodeUnauthorized:
        return REASON_PERMISSION_DENIED
    if code == ErrorCode.ErrCodeInvalidResponse:
        return REASON_INVALID_CATALOG
    if code == ErrorCode.ErrCodeRequestLimit:
        if getattr(error, "reason", "") == REASON_CATALOG_TOO_LARGE:
            return REASON_CATALOG_TOO_LARGE
        return REASON_RATE_LIMITED
    if code == ErrorCode.ErrCodeAgentDiscoveryUnsupported:
        return REASON_DISCOVERY_UNSUPPORTED
    if code in (ErrorCode.ErrCodeAPIInvalidArgument, ErrorCode.ErrCodeAPIInvalidConfig):
        return REASON_INVALID_REQUEST
    if code == ErrorCode.ErrCodeInvalidStateError:
        return REASON_DISCOVERY_CLOSED
    if code == ErrorCode.ErrCodeAPITimeoutError:
        return REASON_DISCOVERY_TIMEOUT
    return REASON_DISCOVERY_UNAVAILABLE


def _normalize_text(value: str) -> str:
    return unicodedata.normalize("NFKC", value or "").casefold()


def _is_separator(char: str) -> bool:
    if char.isspace():
        return True
    return unicodedata.category(char)[:1] in ("P", "S", "Z", "C")


def _is_han(char: str) -> bool:
    code = ord(char)
    return (0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF
            or 0xF900 <= code <= 0xFAFF or 0x20000 <= code <= 0x2FA1F)


MIN_NAME_IN_QUERY_CHARS = 2


def _is_ascii_word_char(char: str) -> bool:
    return char.isascii() and (char.isalnum() or char == "_")


def _bounded_text_in_text(needle: str, text: str) -> bool:
    """Report whether ``needle`` appears outside an ASCII word in ``text``."""
    if not needle or not text:
        return False
    start = text.find(needle)
    while start != -1:
        before = text[start - 1] if start > 0 else ""
        end = start + len(needle)
        after = text[end] if end < len(text) else ""
        if not _is_ascii_word_char(before) and not _is_ascii_word_char(after):
            return True
        start = text.find(needle, start + 1)
    return False


def _name_in_query(name: str, query: str) -> bool:
    """Report whether the whole name appears in the query outside an ASCII word.

    A plain ``name in query`` test lets a short name such as ``ai`` match
    ``email`` and outrank every token match. Requiring word boundaries keeps
    short names from dominating, while Chinese names still match inside a
    sentence because Han characters are not ASCII word characters.
    """
    return _bounded_text_in_text(name, query)


def _query_features(query: str) -> _QueryFeatures:
    normalized = _normalize_text(query).strip()
    if not normalized:
        return _QueryFeatures("", (), ())
    tokens = []
    seen_tokens = set()
    current = []
    for char in normalized + " ":
        if _is_separator(char):
            if current:
                token = "".join(current)
                current = []
                if 2 <= len(token) <= MAX_CANDIDATE_NAME_CHARS and token not in seen_tokens:
                    seen_tokens.add(token)
                    tokens.append(token)
            continue
        current.append(char)
        if len(tokens) >= MAX_QUERY_TOKENS:
            break
    bigrams = []
    seen_bigrams = set()
    for index in range(len(normalized) - 1):
        if not _is_han(normalized[index]) or not _is_han(normalized[index + 1]):
            continue
        bigram = normalized[index:index + 2]
        if bigram in seen_bigrams:
            continue
        seen_bigrams.add(bigram)
        bigrams.append(bigram)
        if len(bigrams) >= MAX_QUERY_BIGRAMS:
            break
    return _QueryFeatures(normalized, tuple(tokens), tuple(bigrams))


def _text_words(text: str) -> frozenset[str]:
    """Split normalized text into separator-delimited words."""
    words = set()
    current = []
    for char in text + " ":
        if _is_separator(char):
            if current:
                words.add("".join(current))
                current = []
            continue
        current.append(char)
    return frozenset(words)


def _token_matches_text(token: str, text: str, words: frozenset[str]) -> bool:
    """Match tokens without letting substrings cross word boundaries.

    ASCII tokens must equal a whole word. Alphabetic tokens of at least three
    characters may also prefix a longer word, so ``refund`` still matches
    ``refunds``. Non-ASCII tokens keep substring matching for CJK text.
    """
    if not token or not text:
        return False
    if not token.isascii():
        return token in text
    if token in words:
        return True
    return (
        len(token) >= 3
        and token.isalpha()
        and any(word.startswith(token) for word in words)
    )


def _score_candidate(features: _QueryFeatures, service: _CatalogService) -> int:
    query = features.normalized
    name = _normalize_text(service.name).strip()
    if not query or not name:
        return 0
    description = _normalize_text(service.description)
    skill_names = tuple(_normalize_text(item.name) for item in service.skills if item.name)
    tags = tuple(_normalize_text(item) for item in service.tags)
    name_words = _text_words(name)
    description_words = _text_words(description)
    skill_or_tag_groups = tuple(
        (item, _text_words(item)) for item in skill_names + tags
    )
    if query == name or query in skill_names or query in tags:
        return 1000
    if (_bounded_text_in_text(query, name)
            or _token_matches_text(query, name, name_words)
            or (len(name) >= MIN_NAME_IN_QUERY_CHARS and _name_in_query(name, query))):
        return 500
    score = 0
    for token in features.tokens:
        if _token_matches_text(token, name, name_words):
            score += 100
        if any(
            _token_matches_text(token, item, words)
            for item, words in skill_or_tag_groups
        ):
            score += 80
        if description and _token_matches_text(token, description, description_words):
            score += 30
    for bigram in features.bigrams:
        if _token_matches_text(bigram, name, name_words):
            score += 10
        if any(
            _token_matches_text(bigram, item, words)
            for item, words in skill_or_tag_groups
        ):
            score += 8
        if description and _token_matches_text(bigram, description, description_words):
            score += 3
    return score


def _valid_candidate_name(name: str) -> bool:
    if not isinstance(name, str) or not name or name.strip() != name:
        return False
    if len(name) > MAX_CANDIDATE_NAME_CHARS:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in name)


def _bounded_skill(raw, metadata: Mapping[str, str] | None = None) -> AgentSkillSummary | None:
    if isinstance(raw, str):
        return AgentSkillSummary(id="", name=raw[:MAX_SKILL_NAME_CHARS])
    if not isinstance(raw, Mapping):
        return None
    skill_id = raw.get("id", "")
    name = raw.get("name", "")
    if not isinstance(skill_id, str) or not isinstance(name, str):
        return None
    skill_id = skill_id[:MAX_SKILL_ID_CHARS]
    name = name[:MAX_SKILL_NAME_CHARS]
    if not skill_id and not name:
        return None
    description = raw.get("description", "")
    if not isinstance(description, str):
        description = ""
    description = description[:MAX_SKILL_DESCRIPTION_CHARS]
    tags_value = raw.get("tags", ())
    tags = []
    if isinstance(tags_value, (list, tuple)):
        for item in tags_value:
            if isinstance(item, str) and item:
                tags.append(item[:MAX_SKILL_TAG_CHARS])
            if len(tags) >= MAX_SKILL_TAGS:
                break
    return AgentSkillSummary(id=skill_id, name=name, description=description, tags=tuple(tags))


def _normalize_catalog_service(service) -> _CatalogService:
    metadata = dict(getattr(service, "metadata", {}) or {})
    description = metadata.get(META_PUBLIC_DESCRIPTION, "")
    if not isinstance(description, str):
        description = ""
    description = description[:MAX_DESCRIPTION_CHARS]
    card_url = metadata.get(META_PUBLIC_CARD_URL, "")
    if not isinstance(card_url, str):
        card_url = ""
    card_url = card_url.strip()
    if len(card_url) > 2048:
        card_url = ""
    skills = []
    raw_skills = metadata.get(META_PUBLIC_SKILLS, "")
    if isinstance(raw_skills, str) and raw_skills:
        try:
            parsed = json.loads(raw_skills)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            for item in parsed:
                skill = _bounded_skill(item)
                if skill is not None:
                    skills.append(skill)
                if len(skills) >= MAX_SKILLS_PER_CANDIDATE:
                    break
    tags = tuple(dict.fromkeys(
        tag for item in skills for tag in item.tags
    ))
    raw_protocols = metadata.get(META_PUBLIC_PROTOCOLS, "")
    protocols = (
        {value.strip().lower() for value in raw_protocols.split(",") if value.strip()}
        if isinstance(raw_protocols, str) else set()
    )
    return _CatalogService(
        namespace=getattr(service, "namespace", ""),
        name=getattr(service, "name", ""),
        description=description,
        skills=tuple(skills),
        tags=tags,
        agent_card_url=card_url,
        supports_a2a=not protocols or "a2a" in protocols,
    )


def normalize_catalog_services(snapshot) -> list[_CatalogService]:
    services = getattr(snapshot, "services", None) or ()
    return [_normalize_catalog_service(item) for item in services]


def rank_services(
    services: Sequence[_CatalogService],
    namespace: str,
    query: str,
    top_k: int,
    *,
    self_service: str = "",
) -> list[_CatalogService]:
    """Deterministically rank current-namespace services by keyword relevance."""
    features = _query_features(query)
    scored = []
    seen = set()
    if len(services) > MAX_AGENT_CATALOG_SERVICES:
        return []
    for service in services:
        if service.namespace != namespace or not service.name or not service.supports_a2a:
            continue
        if service.name == self_service or not _valid_candidate_name(service.name):
            continue
        if service.name in seen:
            continue
        seen.add(service.name)
        score = _score_candidate(features, service)
        if score <= 0:
            continue
        scored.append((score, service))
    scored.sort(key=lambda item: (-item[0], item[1].namespace, item[1].name))
    return [item[1] for item in scored[:top_k]]


def resolve_top_k(top_k, max_candidates: int) -> int:
    if top_k is None:
        top_k = DEFAULT_TOP_K
    if isinstance(top_k, bool) or not isinstance(top_k, int):
        raise ValueError("top_k must be an integer")
    if not 1 <= top_k <= MAX_TOP_K:
        raise ValueError(f"top_k must be in 1..{MAX_TOP_K}")
    return min(top_k, max_candidates)


def validate_query(query) -> str:
    if not isinstance(query, str):
        raise ValueError("query must be a string")
    query = query.strip()
    if not query:
        raise ValueError("query must not be empty")
    if len(query) > MAX_QUERY_CHARS:
        raise ValueError(f"query exceeds {MAX_QUERY_CHARS} characters")
    return query


def validate_task(task) -> str:
    if not isinstance(task, str):
        raise ValueError("task must be a string")
    task = task.strip()
    if not task:
        raise ValueError("task must not be empty")
    if len(task) > MAX_TASK_CHARS:
        raise ValueError(f"task exceeds {MAX_TASK_CHARS} characters")
    return task


def truncate_utf8(text: str, limit: int) -> tuple[str, bool]:
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text, False
    truncated = encoded[:limit]
    while truncated:
        try:
            return truncated.decode("utf-8"), True
        except UnicodeDecodeError:
            truncated = truncated[:-1]
    return "", True


def _parts_text(parts) -> str:
    chunks = []
    for part in parts:
        text = getattr(part, "text", "")
        if text:
            chunks.append(text)
    return "\n".join(chunks)


def _message_text(message) -> str:
    if message is None:
        return ""
    return _parts_text(message.parts)


def _task_text(task) -> str:
    chunks = []
    for artifact in task.artifacts:
        text = _parts_text(artifact.parts)
        if text:
            chunks.append(text)
    status_text = _message_text(task.status.message)
    if status_text:
        chunks.append(status_text)
    return "\n".join(chunks)


class _LimitedAsyncStream(httpx.AsyncByteStream):
    def __init__(self, stream, limit: int):
        self._stream = stream
        self._limit = limit

    async def __aiter__(self):
        total = 0
        async for chunk in self._stream:
            total += len(chunk)
            if total > self._limit:
                raise ResponseTooLargeError("remote Agent response exceeds the size limit")
            yield chunk

    async def aclose(self):
        close = getattr(self._stream, "aclose", None)
        if close is not None:
            await close()


class _SendAdmission:
    """Single-send admission gate applied at the final HTTP transport."""

    def __init__(self, run: AutoDiscoveryRun | None, search: _CandidateSearch | None,
                 outbound_chain: A2AChainContext, deadline: float | None):
        self.run = run
        self.search = search
        self.outbound_chain = outbound_chain
        self.deadline = deadline
        self.response_status: int | None = None
        self._lock = threading.Lock()
        self._consumed = False

    def authorize(self, request: httpx.Request):
        with self._lock:
            if self._consumed:
                raise _AdmissionDenied(STATUS_INVOCATION_FAILED,
                                       "remote Agent request was already sent")
            run = self.run
            # The configured-static entry point has no candidate run.
            if run is not None:
                if run.closed or not run.active:
                    raise _AdmissionDenied(STATUS_CANDIDATE_EXPIRED,
                                           "agent discovery run has ended")
                if run.static_matched:
                    raise _AdmissionDenied(STATUS_CANDIDATE_UNAUTHORIZED,
                                           "dynamic Agent discovery is disabled")
            if self.deadline is not None and time.monotonic() >= self.deadline:
                raise _AdmissionDenied(STATUS_INVOCATION_FAILED,
                                       "Agent invocation deadline exceeded")
            if run is not None:
                if not run.credentials_current():
                    raise _AdmissionDenied(STATUS_CANDIDATE_UNAUTHORIZED,
                                           "catalog credentials changed, run discover_agents again")
                if self.search is not None:
                    if not run.pool.current(self.search):
                        raise _AdmissionDenied(
                            STATUS_CANDIDATE_EXPIRED,
                            "candidate is no longer current, run discover_agents again",
                        )
                    if run.credential_key() != self.search.credential:
                        raise _AdmissionDenied(
                            STATUS_CANDIDATE_UNAUTHORIZED,
                            "catalog credentials changed, run discover_agents again",
                        )
                if run.chain.hop_count >= run.chain.max_hops:
                    raise _AdmissionDenied(STATUS_HOP_LIMIT_EXCEEDED,
                                           "remote Agent hop limit reached")
            headers = request.headers
            for name in CHAIN_HEADERS:
                for key in [key for key in list(headers.keys())
                            if key.lower() == name.lower()]:
                    del headers[key]
            for name, value in self.outbound_chain.headers().items():
                headers[name] = value
            self._consumed = True


class _AdmissionTransport(httpx.AsyncBaseTransport):
    def __init__(self, admission: _SendAdmission, observation: A2ACallObservation | None):
        self._admission = admission
        self._observation = observation
        self._inner = httpx.AsyncHTTPTransport()
        self.started_ns: int | None = None
        self.transport_error: Exception | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self._admission.authorize(request)
        observation = self._observation
        if observation is not None:
            operation = classify_a2a_request(request)
            if operation is not None:
                observation.record_operation(operation)
                self.started_ns = time.monotonic_ns()
        try:
            response = await self._inner.handle_async_request(request)
        except Exception as error:
            self.transport_error = error
            raise
        self._admission.response_status = response.status_code
        if observation is not None and self.started_ns is not None:
            observation.record_status(response.status_code)
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=_LimitedAsyncStream(response.stream, MAX_A2A_RESPONSE_BYTES),
            request=request,
            extensions=response.extensions,
        )

    async def aclose(self):
        await self._inner.aclose()


class HttpClientA2AInvoker:
    """Perform one bounded A2A SendMessage call for one resolved instance card."""

    def __init__(self, *, timeout_seconds: float = DEFAULT_INVOCATION_TIMEOUT_SECONDS,
                 logger=None, metrics=None, reporter=None):
        if not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.timeout_seconds = float(timeout_seconds)
        self.logger = logger if logger is not None else get_ai_logger("a2a")
        self.metrics = metrics if metrics is not None else get_ai_metrics()
        self._reporter = reporter

    async def send_static(
        self, resolved: ResolvedAgentCard, task: str, chain: A2AChainContext, *,
        deadline: float | None = None,
    ) -> InvocationResult:
        """Send once to a configured Agent whose card was resolved by the application."""
        try:
            outbound = chain.next_hop()
        except ChainHopLimitError:
            return InvocationResult(
                status=STATUS_HOP_LIMIT_EXCEEDED, message="remote Agent hop limit reached",
            )
        admission = _SendAdmission(None, None, outbound, deadline)
        return await self.send("", resolved, validate_task(task), admission)

    async def send(self, candidate_id: str, resolved: ResolvedAgentCard, task: str,
                   admission: _SendAdmission) -> InvocationResult:
        from a2a.client import ClientCallContext, ClientConfig, ClientFactory
        from a2a.types import Message, Part, Role, SendMessageRequest

        timeout = self.timeout_seconds
        if admission.deadline is not None:
            remaining = admission.deadline - time.monotonic()
            if remaining <= 0:
                return InvocationResult(
                    candidate_id=candidate_id, status=STATUS_INVOCATION_FAILED,
                    message="Agent invocation deadline exceeded",
                )
            timeout = min(timeout, remaining)
        observation = A2ACallObservation() if self._reporter is not None else None
        transport = _AdmissionTransport(admission, observation)
        client = httpx.AsyncClient(
            transport=transport, follow_redirects=False, timeout=timeout,
        )
        a2a_client = None
        failure = None
        try:
            config = ClientConfig(
                streaming=bool(resolved.card.capabilities.streaming),
                polling=False,
                httpx_client=client,
                supported_protocol_bindings=["JSONRPC", "HTTP+JSON"],
            )
            a2a_client = ClientFactory(config).create(resolved.client_card())
            request = SendMessageRequest(message=Message(
                message_id=str(uuid.uuid4()),
                role=Role.ROLE_USER,
                parts=[Part(text=task)],
            ))
            context = ClientCallContext(
                timeout=timeout, service_parameters=admission.outbound_chain.headers(),
            )
            return await self._consume(candidate_id, a2a_client, request, context, observation)
        except asyncio.CancelledError as error:
            failure = error
            raise
        except BaseException as error:
            failure = transport.transport_error or error
            denied = _find_admission_denied(error)
            if denied is not None:
                return InvocationResult(
                    candidate_id=candidate_id, status=denied.status, message=str(denied),
                )
            if isinstance(error, ResponseTooLargeError) or _find_cause(error, ResponseTooLargeError):
                return InvocationResult(
                    candidate_id=candidate_id, status=STATUS_INVOCATION_FAILED,
                    message="remote Agent response exceeds the size limit",
                )
            if admission.response_status in (401, 403) or _http_status(error) in (401, 403):
                return InvocationResult(
                    candidate_id=candidate_id, status=STATUS_REQUEST_REJECTED,
                    message="remote Agent endpoint rejected the request credentials",
                )
            self.logger.warning_throttled(
                ("auto-discovery-send", resolved.card.name),
                "Polaris A2A auto discovery invocation failed: candidate=%s error=%r",
                candidate_id, error,
            )
            return InvocationResult(
                candidate_id=candidate_id, status=STATUS_INVOCATION_FAILED,
                message="remote Agent invocation failed",
            )
        finally:
            try:
                if transport.started_ns is not None:
                    await self._report(resolved, observation, transport.started_ns, failure)
            finally:
                await await_completion(self._close_clients(a2a_client, client))

    @staticmethod
    async def _close_clients(a2a_client, http_client):
        try:
            if a2a_client is not None:
                await a2a_client.close()
        except Exception:
            pass
        finally:
            try:
                await http_client.aclose()
            except Exception:
                pass

    async def _report(self, resolved, observation, started_ns, error):
        completed_at = time.time()
        delay_ns = max(1, time.monotonic_ns() - started_ns)
        status = classify_a2a_call(observation, error)
        try:
            await self._reporter.report(
                service=resolved.card.name,
                host=resolved.host,
                port=resolved.port,
                method=observation.operation,
                instance_type=InstanceType.A2A,
                started_at=started_ns / 1_000_000_000,
                success=status == RetStatus.RetSuccess,
                timeout=status == RetStatus.RetTimeout,
                ret_status=status,
                ret_code=ret_code_for_status(status, observation.http_status),
                http_status=observation.http_status,
                completed_at=completed_at,
                delay_ns=delay_ns,
            )
        except Exception as report_error:
            self.logger.warning_throttled(
                ("auto-discovery-report", resolved.card.name),
                "Failed to report A2A invocation for %s: %r",
                resolved.card.name, report_error,
            )

    async def _consume(self, candidate_id, client, request, context,
                       observation=None) -> InvocationResult:
        from a2a.types import TaskState

        final_message = None
        state = None
        task_id = ""
        texts = []
        saw_payload = False
        async for response in client.send_message(request, context=context):
            if observation is not None:
                observation.observe_result(response)
            payload = response.WhichOneof("payload")
            if payload == "message":
                final_message = response.message
                saw_payload = True
            elif payload == "task":
                task = response.task
                saw_payload = True
                task_id = task.id or task_id
                state = task.status.state
                snapshot_text = _task_text(task)
                if snapshot_text:
                    texts.append(snapshot_text)
            elif payload == "status_update":
                update = response.status_update
                saw_payload = True
                task_id = task_id or update.task_id
                state = update.status.state
                status_text = _message_text(update.status.message)
                if status_text:
                    texts.append(status_text)
            elif payload == "artifact_update":
                update = response.artifact_update
                saw_payload = True
                task_id = task_id or update.task_id
                artifact_text = _parts_text(update.artifact.parts)
                if artifact_text:
                    texts.append(artifact_text)
        if final_message is not None:
            return self._result(
                candidate_id, STATUS_COMPLETED, _message_text(final_message),
                final_message.task_id or task_id,
            )
        if not saw_payload:
            return InvocationResult(
                candidate_id=candidate_id, status=STATUS_INVOCATION_FAILED,
                message="remote Agent returned no message or task",
            )
        text = "\n".join(item for item in texts if item)
        if state == TaskState.TASK_STATE_COMPLETED:
            status = STATUS_COMPLETED
        elif state == TaskState.TASK_STATE_INPUT_REQUIRED:
            status = STATUS_INPUT_REQUIRED
        elif state == TaskState.TASK_STATE_AUTH_REQUIRED:
            status = STATUS_AUTH_REQUIRED
        elif state in (TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING,
                       TaskState.TASK_STATE_UNSPECIFIED, None):
            status = STATUS_PENDING
        elif state in (TaskState.TASK_STATE_FAILED, TaskState.TASK_STATE_REJECTED,
                       TaskState.TASK_STATE_CANCELED):
            status = STATUS_FAILED
        else:
            return InvocationResult(
                candidate_id=candidate_id, status=STATUS_INVOCATION_FAILED,
                message="remote Agent returned an invalid task state",
            )
        return self._result(candidate_id, status, text, task_id)

    @staticmethod
    def _result(candidate_id, status, text, task_id) -> InvocationResult:
        truncated_text, truncated = truncate_utf8(text, MAX_RESULT_TEXT_BYTES)
        task_id = task_id[:MAX_TASK_ID_CHARS] if isinstance(task_id, str) else ""
        message = "remote Agent response was truncated" if truncated else ""
        return InvocationResult(
            candidate_id=candidate_id,
            status=status,
            text=truncated_text,
            task_id=task_id,
            message=message,
        )


def _find_cause(error: BaseException, target: type) -> bool:
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, target):
            return True
        current = current.__cause__ or current.__context__
    return False


def _find_admission_denied(error: BaseException) -> _AdmissionDenied | None:
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, _AdmissionDenied):
            return current
        current = current.__cause__ or current.__context__
    return None


def _http_status(error: BaseException) -> int | None:
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        response = getattr(current, "response", None)
        status = getattr(response, "status_code", None)
        if isinstance(status, int):
            return status
        current = current.__cause__ or current.__context__
    return None


class PolarisAutoDiscovery:
    """Own catalog search, candidate invalidation, static fallback and invocation."""

    def __init__(
        self,
        discovery_api,
        namespace: str = "default",
        *,
        max_candidates: int = 10,
        max_hops: int = 3,
        self_service: str = "",
        protocol_binding: str = "",
        static_target_matcher=None,
        static_fallback=None,
        catalog=None,
        invoker=None,
        logger=None,
        metrics=None,
        invocation_timeout: float = DEFAULT_INVOCATION_TIMEOUT_SECONDS,
    ):
        if discovery_api is None and catalog is None:
            raise ValueError("A Polaris AgentDiscoveryAPI is required")
        if not isinstance(namespace, str) or not namespace.strip():
            raise ValueError("namespace is required")
        if type(max_candidates) is not int or not 1 <= max_candidates <= MAX_TOP_K:
            raise ValueError(f"max_candidates must be in 1..{MAX_TOP_K}")
        if type(max_hops) is not int or not 1 <= max_hops <= 5:
            raise ValueError("max_hops must be in 1..5")
        if static_target_matcher is not None and not callable(static_target_matcher):
            raise TypeError("static_target_matcher must be callable")
        if static_fallback is not None and not callable(static_fallback):
            raise TypeError("static_fallback must be callable")
        self.discovery_api = discovery_api
        self.namespace = namespace.strip()
        self.max_candidates = max_candidates
        self.max_hops = max_hops
        self.self_service = (self_service or "").strip()
        self.protocol_binding = normalize_protocol_binding(protocol_binding)
        self.static_target_matcher = static_target_matcher
        self.static_fallback = static_fallback
        self.catalog = catalog
        self.logger = logger if logger is not None else get_ai_logger("a2a")
        self.metrics = metrics if metrics is not None else get_ai_metrics()
        self.invoker = invoker if invoker is not None else HttpClientA2AInvoker(
            timeout_seconds=invocation_timeout, logger=self.logger, metrics=self.metrics,
        )
        self._closed = False
        self._lock = RLock()
        self._runs: set[AutoDiscoveryRun] = set()

    def static_target_matched(self, root_task: str) -> bool:
        if self.static_target_matcher is None:
            return False
        try:
            return bool(self.static_target_matcher(root_task))
        except Exception as error:
            self.logger.warning_throttled(
                ("static-matcher", self.namespace),
                "Polaris auto discovery static matcher failed: %s", error,
            )
            return False

    def new_run(
        self,
        root_task: str,
        *,
        chain: A2AChainContext,
        credential: str = "",
        principal: str = "",
        tenant: str = "",
        caller_key: str = "",
        deadline: float | None = None,
        static_matched: bool | None = None,
        self_service: str = "",
        credential_validator: Callable[[tuple[str, str, str]], bool] | None = None,
    ) -> AutoDiscoveryRun:
        self._check_open()
        if static_matched is None:
            static_matched = self.static_target_matched(root_task)
        chain = chain.tightened(self.max_hops)
        run = AutoDiscoveryRun(
            self.namespace,
            root_task,
            chain=chain,
            credential=credential,
            principal=principal,
            tenant=tenant,
            caller_key=caller_key,
            deadline=deadline,
            static_matched=static_matched,
            self_service=self_service,
            credential_validator=credential_validator,
        )
        with self._lock:
            self._runs.add(run)
        if static_matched:
            self.metrics.inc("a2a_auto_discovery_static_match_total",
                             namespace=self.namespace, matched="true")
        else:
            self.metrics.inc("a2a_auto_discovery_static_match_total",
                             namespace=self.namespace, matched="false")
        return run

    def close_run(self, run: AutoDiscoveryRun | None):
        if run is None:
            return
        run.close()
        with self._lock:
            self._runs.discard(run)

    async def discover(self, run: AutoDiscoveryRun, query, top_k=None) -> DiscoverResult:
        query = validate_query(query)
        limit = resolve_top_k(top_k, self.max_candidates)
        self._check_run(run)
        search = run.pool.begin()
        credential = run.credential_key()
        candidates: list[AgentCandidate] = []
        reason = ""
        internal_reason = ""
        catalog_error = None
        started = time.monotonic()
        if self._deadline_expired(run):
            catalog_error = CatalogUnavailableError("Agent discovery deadline exceeded")
        if catalog_error is None:
            try:
                snapshot = await self._load_catalog(run)
                services = normalize_catalog_services(snapshot)
                if len(services) > MAX_AGENT_CATALOG_SERVICES:
                    internal_reason = REASON_CATALOG_TOO_LARGE
                    reason = REASON_CATALOG_TOO_LARGE
                else:
                    ranked = rank_services(
                        services, self.namespace, query, limit,
                        self_service=run.self_service or self.self_service,
                    )
                    if ranked:
                        candidates = [
                            AgentCandidate(
                                candidate_id=str(uuid.uuid4()),
                                namespace=service.namespace,
                                service=service.name,
                                description=service.description,
                                skills=service.skills,
                                agent_card_url=service.agent_card_url or None,
                            )
                            for service in ranked
                        ]
                    else:
                        reason = REASON_NO_ELIGIBLE_MATCH
            except asyncio.CancelledError:
                self.metrics.inc("a2a_auto_discovery_search_total",
                                 namespace=self.namespace, reason="canceled")
                raise
            except Exception as error:
                catalog_error = error
                internal_reason = catalog_error_reason(error)
        elapsed = time.monotonic() - started
        if catalog_error is not None:
            if not internal_reason:
                internal_reason = catalog_error_reason(catalog_error)
            visible = (REASON_DISCOVERY_UNAVAILABLE
                       if internal_reason in _TEMPORARY_REASONS else internal_reason)
            if internal_reason in _FALLBACK_REASONS and self.static_fallback is not None:
                fallback = await self._try_static_fallback(run, search, internal_reason)
                if fallback is not None:
                    self.metrics.inc("a2a_auto_discovery_search_total",
                                     namespace=self.namespace, reason=REASON_STATIC_FALLBACK)
                    self.metrics.inc("a2a_auto_discovery_fallback_total",
                                     namespace=self.namespace, reason=internal_reason)
                    self.logger.info(
                        "Polaris auto discovery search: namespace=%s reason=%s fallback=%s elapsed=%.3f",
                        self.namespace, REASON_STATIC_FALLBACK, fallback.status, elapsed,
                    )
                    return DiscoverResult(
                        (), REASON_STATIC_FALLBACK, fallback, internal_reason,
                    )
            self.metrics.inc("a2a_auto_discovery_search_total",
                             namespace=self.namespace, reason=visible)
            self.logger.info(
                "Polaris auto discovery search: namespace=%s reason=%s elapsed=%.3f",
                self.namespace, internal_reason or visible, elapsed,
            )
            return DiscoverResult((), visible, None, internal_reason)
        if not run.credentials_current() or not run.pool.commit(search, candidates, credential):
            candidates = []
            reason = REASON_SEARCH_SUPERSEDED
        outcome = internal_reason or reason or "success"
        self.metrics.inc("a2a_auto_discovery_search_total",
                         namespace=self.namespace, reason=outcome)
        self.logger.info(
            "Polaris auto discovery search: namespace=%s outcome=%s matches=%d elapsed=%.3f",
            self.namespace, outcome, len(candidates), elapsed,
        )
        return DiscoverResult(tuple(candidates), reason, None, internal_reason)

    async def invoke(self, run: AutoDiscoveryRun, candidate_id, task) -> InvocationResult:
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise ValueError("candidate_id must not be empty")
        candidate_id = candidate_id.strip()
        task = validate_task(task)
        self._check_run(run)
        candidate, search = run.pool.lookup(candidate_id)
        if candidate is None:
            result = self._candidate_expired(candidate_id)
        elif search.credential != run.credential_key():
            result = InvocationResult(
                candidate_id=candidate_id, status=STATUS_CANDIDATE_UNAUTHORIZED,
                message="catalog credentials changed, run discover_agents again",
            )
        elif run.chain.hop_count >= run.chain.max_hops:
            # Every delegation is a sibling branch of the inbound chain, so depth
            # comes from the inbound hop count, not from earlier invokes in this run.
            result = InvocationResult(
                candidate_id=candidate_id, status=STATUS_HOP_LIMIT_EXCEEDED,
                message="remote Agent hop limit reached",
            )
        else:
            result = await self._invoke_candidate(run, candidate, task, search)
            if result.status == STATUS_COMPLETED and search is not None:
                run.pool.mark_hit(search)
                self.metrics.inc("a2a_auto_discovery_hit_total", namespace=self.namespace)
        # Count exactly one invocation per call, whatever path produced the result.
        self.metrics.inc("a2a_auto_discovery_invocation_total",
                         namespace=self.namespace, status=result.status)
        if result.status == STATUS_HOP_LIMIT_EXCEEDED:
            self.metrics.inc("a2a_auto_discovery_hop_limit_total", namespace=self.namespace)
        self.logger.info(
            "Polaris auto discovery invocation: namespace=%s service=%s status=%s hop=%d max=%d",
            self.namespace, candidate.service if candidate is not None else "", result.status,
            run.chain.hop_count, run.chain.max_hops,
        )
        return result

    async def _load_catalog(self, run: AutoDiscoveryRun):
        if self.catalog is not None:
            if hasattr(self.catalog, "get_agent_services"):
                value = self.catalog.get_agent_services(run.namespace)
            else:
                value = self.catalog(run.namespace)
            if inspect.isawaitable(value):
                value = await value
            return value
        return await self.discovery_api.async_get_agent_services(
            GetAgentServicesRequest(run.namespace),
        )

    async def _try_static_fallback(self, run: AutoDiscoveryRun,
                                   search: _CandidateSearch,
                                   internal_reason: str) -> InvocationResult | None:
        try:
            root_task = validate_task(run.root_task)
        except ValueError:
            return None
        if not run.pool.can_fallback(search):
            return None
        if run.chain.hop_count >= run.chain.max_hops:
            self.metrics.inc("a2a_auto_discovery_hop_limit_total", namespace=self.namespace)
            return None
        try:
            target = self.static_fallback(root_task)
            if inspect.isawaitable(target):
                target = await target
        except Exception as error:
            self.logger.warning_throttled(
                ("static-fallback", self.namespace),
                "Polaris auto discovery static fallback failed: %s", error,
            )
            return None
        if not isinstance(target, StaticAgentTarget):
            return None
        if (not target.namespace or target.namespace != self.namespace
                or not _valid_candidate_name(target.service)
                or target.service in (self.self_service, run.self_service)):
            self.logger.warning(
                "Polaris auto discovery ignored an invalid static fallback for namespace %s",
                self.namespace,
            )
            return None
        if not run.credentials_current() or not run.pool.admit_fallback(search):
            return None
        candidate = AgentCandidate(
            candidate_id="", namespace=target.namespace, service=target.service,
        )
        result = await self._invoke_candidate(run, candidate, root_task, None)
        self.metrics.inc("a2a_auto_discovery_invocation_total",
                         namespace=self.namespace, status=result.status)
        if result.status == STATUS_CANDIDATE_EXPIRED:
            return None
        return replace(result, reason=internal_reason)

    def _candidate_expired(self, candidate_id: str) -> InvocationResult:
        return InvocationResult(
            candidate_id=candidate_id, status=STATUS_CANDIDATE_EXPIRED,
            message="candidate is no longer current, run discover_agents again",
        )

    async def _invoke_candidate(self, run: AutoDiscoveryRun, candidate: AgentCandidate,
                                task: str,
                                search: _CandidateSearch | None) -> InvocationResult:
        candidate_id = candidate.candidate_id
        if not run.credentials_current():
            return InvocationResult(
                candidate_id=candidate_id, status=STATUS_CANDIDATE_UNAUTHORIZED,
                message="catalog credentials changed, run discover_agents again",
            )
        revalidation_status = (STATUS_REVALIDATION_FAILED if search is not None
                               else STATUS_INVOCATION_FAILED)
        if self._deadline_expired(run):
            return InvocationResult(
                candidate_id=candidate_id, status=revalidation_status,
                reason=REASON_DISCOVERY_TIMEOUT,
                message="Agent invocation deadline exceeded",
            )
        try:
            response = await self.discovery_api.async_discover_agent_instances(
                DiscoverAgentInstancesRequest(candidate.namespace, candidate.service),
            )
        except asyncio.CancelledError:
            raise
        except SDKError as error:
            return self._instance_error_result(candidate_id, error, revalidation_status)
        except Exception:
            return InvocationResult(
                candidate_id=candidate_id, status=revalidation_status,
                reason=REASON_DISCOVERY_UNAVAILABLE,
                message="candidate could not be revalidated",
            )
        if search is not None:
            if not run.pool.current(search) or run.credential_key() != search.credential:
                return self._candidate_expired(candidate_id)
        if not run.credentials_current():
            return InvocationResult(
                candidate_id=candidate_id, status=STATUS_CANDIDATE_UNAUTHORIZED,
                message="catalog credentials changed, run discover_agents again",
            )
        if run.closed or not run.active:
            return self._candidate_expired(candidate_id)
        instances = [] if response is None else response.get_instances()
        resolved = self._select_instance(candidate, instances, run)
        if resolved is None:
            return InvocationResult(
                candidate_id=candidate_id, status=STATUS_CANDIDATE_UNAVAILABLE,
                message="candidate has no usable instance",
            )
        try:
            # The outbound chain only feeds this request's headers; run.chain keeps
            # the inbound depth, so parallel delegations in one run do not stack.
            outbound = run.chain.next_hop()
        except ChainHopLimitError:
            return InvocationResult(
                candidate_id=candidate_id, status=STATUS_HOP_LIMIT_EXCEEDED,
                message="remote Agent hop limit reached",
            )
        admission = _SendAdmission(run, search, outbound, run.deadline)
        try:
            result = await self.invoker.send(candidate_id, resolved, task, admission)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            denied = _find_admission_denied(error)
            if denied is not None:
                return InvocationResult(
                    candidate_id=candidate_id, status=denied.status, message=str(denied),
                )
            return InvocationResult(
                candidate_id=candidate_id, status=STATUS_INVOCATION_FAILED,
                message="remote Agent invocation failed",
            )
        return result

    def _instance_error_result(self, candidate_id: str, error: SDKError,
                               revalidation_status: str) -> InvocationResult:
        if error.server_code == ServerCode.NotFoundService:
            return InvocationResult(
                candidate_id=candidate_id, status=STATUS_CANDIDATE_UNAVAILABLE,
                message="candidate is no longer visible, run discover_agents again",
            )
        if error.err_code == ErrorCode.ErrCodeUnauthorized:
            return InvocationResult(
                candidate_id=candidate_id, status=STATUS_CANDIDATE_UNAUTHORIZED,
                reason=REASON_PERMISSION_DENIED,
                message="candidate is no longer authorized",
            )
        return InvocationResult(
            candidate_id=candidate_id, status=revalidation_status,
            reason=catalog_error_reason(error),
            message="candidate could not be revalidated",
        )

    def _select_instance(self, candidate: AgentCandidate, instances,
                         run: AutoDiscoveryRun) -> ResolvedAgentCard | None:
        usable = []
        for instance in instances:
            metadata = instance.get_metadata()
            if PUSH_EMPTY_PROTECTION_METADATA in metadata:
                continue
            if not instance.is_healthy() or instance.is_isolated():
                continue
            if instance.get_service() and instance.get_service() != candidate.service:
                continue
            try:
                resolved = PolarisA2AResolver._resolve_instance(
                    None, candidate.service, self.protocol_binding, instance,
                )
            except (ValueError, TypeError, LookupError):
                continue
            if resolved is not None:
                usable.append(resolved)
        if not usable:
            return None
        usable.sort(key=lambda item: item.instance_id)
        index = _stable_index(run.caller_key, len(usable))
        return usable[index]

    def _check_open(self):
        if self._closed:
            raise RuntimeError("Polaris auto discovery is closed")

    def _check_run(self, run: AutoDiscoveryRun | None):
        self._check_open()
        if run is None or run.closed or not run.active:
            raise RuntimeError("agent discovery requires an active run")
        if run.static_matched:
            raise PermissionError(
                "dynamic Agent discovery is disabled for a statically matched run",
            )

    @staticmethod
    def _deadline_expired(run: AutoDiscoveryRun) -> bool:
        return run.deadline is not None and time.monotonic() >= run.deadline

    def close(self):
        """Reject new calls, cancel candidate pools and release pending state."""
        self._closed = True
        with self._lock:
            runs = list(self._runs)
            self._runs.clear()
        for run in runs:
            run.close()


def resolve_static_candidate(controller: PolarisAutoDiscovery, target) -> AgentCandidate | None:
    """Validate an application-selected static target for the same namespace."""
    if not isinstance(target, StaticAgentTarget):
        return None
    if (not target.namespace or target.namespace != controller.namespace
            or not _valid_candidate_name(target.service)
            or target.service == controller.self_service):
        return None
    return AgentCandidate(
        candidate_id="", namespace=target.namespace, service=target.service,
    )
