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
import unicodedata
from threading import RLock

from polaris.pkg.model.service import RetStatus


def is_timeout_error(error: BaseException) -> bool:
    """Whether an exception represents a call timeout across supported clients."""
    if isinstance(error, BaseExceptionGroup):
        return any(is_timeout_error(item) for item in error.exceptions)
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return True
    for module_name in ("httpx", "httpx2"):
        try:
            module = __import__(module_name)
        except ImportError:
            continue
        timeout_error = getattr(module, "TimeoutException", None)
        if isinstance(timeout_error, type) and isinstance(error, timeout_error):
            return True
    try:
        from a2a.client.errors import A2AClientTimeoutError
    except ImportError:
        return False
    return isinstance(error, A2AClientTimeoutError)


def ret_code_for_status(status: int, http_status: int) -> int:
    """Return the v2 RetCode rule: 0 on success, HTTP 4xx/5xx, else -1."""
    if status == RetStatus.RetSuccess:
        return 0
    if isinstance(http_status, int) and 400 <= http_status <= 599:
        return http_status
    return -1


class ToolLabelLimiter:
    """Bound MCP Tool label cardinality and escape aggregate-label names."""

    MAX_LENGTH_BYTES = 256
    MAX_DISTINCT = 1024
    INVALID = "__invalid__"
    OVERFLOW = "__overflow__"

    def __init__(self, max_length_bytes: int = MAX_LENGTH_BYTES,
                 max_distinct: int = MAX_DISTINCT):
        self._lock = RLock()
        self._max_length_bytes = max_length_bytes
        self._max_distinct = max_distinct
        self._labels = set()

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
        with self._lock:
            if label in self._labels:
                return label
            if len(self._labels) >= self._max_distinct:
                return self.OVERFLOW
            self._labels.add(label)
            return label

    def count(self) -> int:
        with self._lock:
            return len(self._labels)
