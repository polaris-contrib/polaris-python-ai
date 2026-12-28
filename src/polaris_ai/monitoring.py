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

"""Framework-independent helpers shared by AI call observations."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import time
import unicodedata
from collections import OrderedDict
from functools import lru_cache
from threading import RLock

from polaris.pkg.model.service import RetStatus

_TIMEOUT_CLASS_NAMES = frozenset({
    "TimeoutException",
    "ReadTimeout",
    "ConnectTimeout",
    "WriteTimeout",
    "PoolTimeout",
})


@lru_cache(maxsize=1)
def _timeout_error_types() -> tuple[type[BaseException], ...]:
    """Resolve the installed timeout exception types once per process."""
    candidates: list[type[BaseException]] = [TimeoutError, asyncio.TimeoutError]
    for module_name in ("httpx", "httpx2"):
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        timeout_error = getattr(module, "TimeoutException", None)
        if isinstance(timeout_error, type) and issubclass(timeout_error, BaseException):
            candidates.append(timeout_error)
    try:
        from a2a.client.errors import A2AClientTimeoutError
    except ImportError:
        pass
    else:
        candidates.append(A2AClientTimeoutError)
    return tuple(dict.fromkeys(candidates))


def is_timeout_error(error: BaseException) -> bool:
    """Whether an exception represents a call timeout across supported clients."""
    timeout_types = _timeout_error_types()
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, BaseExceptionGroup):
            if any(is_timeout_error(item) for item in current.exceptions):
                return True
        elif isinstance(current, timeout_types):
            return True
        elif current.__class__.__name__ in _TIMEOUT_CLASS_NAMES:
            return True
        current = current.__cause__ or current.__context__
    return False


def require_v2_monitoring_support():
    """Return the Core v2 metric contract or fail with an actionable error.

    The paired ``polaris-python`` feature branch keeps the published ``0.2.0``
    version, so a dependency range cannot distinguish the monitoring-capable
    build from an older wheel. This capability check turns that ambiguity into
    one clear error at the first monitoring entry point.
    """
    try:
        from polaris.pkg.config.stat_reporter import PrometheusConfig
        from polaris.pkg.model.service import ServiceCallResult
        from polaris.plugin.stat_reporter import v2
    except ImportError as error:
        raise RuntimeError(
            "Polaris v2 call monitoring requires the paired polaris-python "
            "feature build with the Prometheus v2 reporter",
        ) from error
    missing_constants = [
        name for name in ("V2_METRICS", "V2_PULL_LABELS", "V2_PUSH_LABELS")
        if not hasattr(v2, name)
    ]
    parameters = inspect.signature(PrometheusConfig).parameters
    missing_fields = [
        name for name in ("report_version", "interval") if name not in parameters
    ]
    result_parameters = inspect.signature(ServiceCallResult).parameters
    missing_result_fields = [
        name for name in ("tool_name", "http_status", "completed_at", "delay_ns")
        if name not in result_parameters
    ]
    if missing_constants or missing_fields or missing_result_fields:
        raise RuntimeError(
            "Polaris v2 call monitoring requires the paired polaris-python "
            "feature build; missing "
            f"constants={missing_constants or 'none'} "
            f"PrometheusConfig fields={missing_fields or 'none'} "
            f"ServiceCallResult fields={missing_result_fields or 'none'}",
        )
    return v2.V2_METRICS, v2.V2_PULL_LABELS, v2.V2_PUSH_LABELS


def stat_reporting_enabled(context) -> bool:
    """Check SDK statistics configuration and the configured v2 contract."""
    get_config = getattr(context, "get_config", None)
    if not callable(get_config):
        return False
    reporter = get_config().get_global().get_stat_reporter()
    if not reporter.enable:
        return False
    prometheus = reporter.plugin.get("prometheus", {})
    version = (prometheus.get("reportVersion", 1) if isinstance(prometheus, dict)
               else getattr(prometheus, "report_version", 1))
    if str(version) == "2":
        require_v2_monitoring_support()
    return True


def ret_code_for_status(status: int, http_status: int) -> int:
    """Return the v2 RetCode rule: 0 on success, HTTP 4xx/5xx, else -1."""
    if status == RetStatus.RetSuccess:
        return 0
    if isinstance(http_status, int) and 400 <= http_status <= 599:
        return http_status
    return -1


class ToolLabelLimiter:
    """Bound MCP Tool label cardinality with an expiring LRU.

    Labels are retained while recently used instead of permanently reserving
    the first ``max_distinct`` names. This keeps cardinality bounded without
    forcing every later Tool into ``__overflow__`` for the process lifetime.
    """

    MAX_LENGTH_BYTES = 256
    MAX_DISTINCT = 1024
    DEFAULT_TTL_SECONDS = 3600.0
    INVALID = "__invalid__"
    OVERFLOW = "__overflow__"

    def __init__(self, max_length_bytes: int = MAX_LENGTH_BYTES,
                 max_distinct: int = MAX_DISTINCT,
                 ttl_seconds: float | None = DEFAULT_TTL_SECONDS,
                 clock=time.monotonic):
        if max_distinct < 0:
            raise ValueError("max_distinct must be nonnegative")
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive or None")
        self._lock = RLock()
        self._max_length_bytes = max_length_bytes
        self._max_distinct = max_distinct
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._labels: OrderedDict[str, float] = OrderedDict()

    def _purge_expired(self, now: float):
        if self._ttl_seconds is None:
            return
        while self._labels:
            label, last_seen = next(iter(self._labels.items()))
            if now - last_seen < self._ttl_seconds:
                return
            self._labels.popitem(last=False)

    def normalize(self, name) -> str:
        if not isinstance(name, str) or not name:
            return self.INVALID
        try:
            encoded = name.encode("utf-8")
        except UnicodeEncodeError:
            return self.INVALID
        if len(encoded) > self._max_length_bytes:
            return self.INVALID
        if any(unicodedata.category(char) == "Cc" for char in name):
            return self.INVALID
        if name.lstrip("\\") in (self.INVALID, self.OVERFLOW):
            label = "\\" + name
        else:
            label = name
        now = self._clock()
        with self._lock:
            self._purge_expired(now)
            if label in self._labels:
                self._labels.move_to_end(label)
                self._labels[label] = now
                return label
            if self._max_distinct == 0:
                return self.OVERFLOW
            while len(self._labels) >= self._max_distinct:
                self._labels.popitem(last=False)
            self._labels[label] = now
            return label

    def count(self) -> int:
        with self._lock:
            self._purge_expired(self._clock())
            return len(self._labels)
