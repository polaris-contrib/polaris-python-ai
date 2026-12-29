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

"""Framework-independent call result reporting for AI adapters."""

import asyncio
import inspect
import queue
import threading
import time
from threading import RLock

from polaris.pkg.model.service import (
    Instance,
    RetStatus,
    ServiceCallResult,
    ServiceInfo,
)

from polaris_ai.log import get_ai_logger

AI_COUNTERS = (
    "a2a_discovery_total",
    "a2a_invalid_instance_total",
    "a2a_fallback_total",
    "a2a_fallback_expired_total",
    "a2a_instance_switch_total",
    "a2a_retry_total",
    "mcp_replica_switch_total",
    "mcp_replica_rejected_total",
    "mcp_replica_connect_failure_total",
    "skill_load_failure_total",
    "a2a_auto_discovery_static_match_total",
    "a2a_auto_discovery_search_total",
    "a2a_auto_discovery_hit_total",
    "a2a_auto_discovery_invocation_total",
    "a2a_auto_discovery_fallback_total",
    "a2a_auto_discovery_hop_limit_total",
)
DEFAULT_MAX_METRIC_SERIES = 1024

_metrics_lock = RLock()
_default_metrics = None
_STOP = object()


def _close_with_timeout(close, timeout: float):
    """Call one optional timeout-aware close callback without guessing."""
    try:
        parameters = inspect.signature(close).parameters
    except (TypeError, ValueError):
        return close()
    timeout_parameter = parameters.get("timeout")
    if timeout_parameter is not None:
        if timeout_parameter.kind == inspect.Parameter.POSITIONAL_ONLY:
            return close(timeout)
        if timeout_parameter.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return close(timeout=timeout)
    if any(parameter.kind == inspect.Parameter.VAR_KEYWORD
           for parameter in parameters.values()):
        return close(timeout=timeout)
    return close()


async def close_reporter(reporter, timeout: float = 1.0) -> bool:
    """Close one reporter off the event loop and return its drain result."""
    return await asyncio.to_thread(close_reporter_sync, reporter, timeout)


def close_reporter_sync(reporter, timeout: float = 1.0) -> bool:
    """Close one reporter synchronously and return its drain result."""
    close = getattr(reporter, "close", None)
    if not callable(close):
        return True
    result = _close_with_timeout(close, timeout)
    return True if result is None else bool(result)


class PolarisAIMetrics:
    """In-process counters with bounded, non-sensitive labels.

    Labels may describe namespace, service, protocol binding and a short
    reason. Caller keys, full URLs, cards and arbitrary card content must not
    be used as labels. Once ``max_series`` distinct label sets are stored, new
    label sets are aggregated into one overflow series per metric name.
    """

    def __init__(self, max_series: int = DEFAULT_MAX_METRIC_SERIES):
        if type(max_series) is not int or max_series <= 0:
            raise ValueError("max_series must be a positive integer")
        self._lock = RLock()
        self.max_series = max_series
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], int] = {}

    def inc(self, name: str, **labels):
        if name not in AI_COUNTERS:
            raise ValueError(f"Unknown AI metric {name!r}")
        key = (
            name,
            tuple(sorted(
                (str(label), str(value)) for label, value in labels.items()
            )),
        )
        with self._lock:
            if key in self._counters:
                self._counters[key] += 1
                return
            if len(self._counters) < self.max_series:
                self._counters[key] = 1
                return
            overflow = (name, (("__overflow__", "true"),))
            self._counters[overflow] = self._counters.get(overflow, 0) + 1

    def snapshot(self) -> dict[tuple[str, tuple[tuple[str, str], ...]], int]:
        """Return a copy of all counter values."""
        with self._lock:
            return dict(self._counters)

    def reset(self):
        with self._lock:
            self._counters.clear()


def get_ai_metrics() -> PolarisAIMetrics:
    """Return the process-wide default AI metrics registry."""
    global _default_metrics
    with _metrics_lock:
        if _default_metrics is None:
            _default_metrics = PolarisAIMetrics()
        return _default_metrics


def set_ai_metrics(metrics: PolarisAIMetrics | None):
    """Replace the process-wide default registry, mainly for tests."""
    global _default_metrics
    with _metrics_lock:
        _default_metrics = metrics


class PolarisCallReporter:
    """Report one logical AI call without changing its business result.

    Results are put on a bounded queue and delivered serially by one worker
    thread, so a slow SDK consumer never blocks business calls.
    """

    DEFAULT_QUEUE_CAPACITY = 256

    def __init__(
        self,
        consumer,
        namespace: str,
        *,
        caller_service: str = "",
        labels: str = "",
        caller_ip: str = "",
        logger=None,
        queue_capacity: int = DEFAULT_QUEUE_CAPACITY,
    ):
        if consumer is None:
            raise ValueError("A ConsumerAPI is required")
        self.consumer = consumer
        self.namespace = namespace.strip() or "default"
        self.caller_service = caller_service.strip()
        self.labels = labels
        self.caller_ip = caller_ip
        self.logger = logger if logger is not None else get_ai_logger("metrics")
        self._queue = queue.Queue(maxsize=max(1, int(queue_capacity)))
        self._worker = None
        self._lock = RLock()
        self._stop_placed = False
        self._async_loop = None
        self._closed = False
        self.dropped = 0
        self.delivered = 0
        self.stream_errors = 0
        self.update_failures = {}

    def note_stream_error(self):
        """Count one call whose result stream ended abnormally."""
        with self._lock:
            self.stream_errors += 1

    def _count_dropped(self):
        with self._lock:
            self.dropped += 1

    def stats(self) -> dict:
        """Return one consistent snapshot of delivery and worker state."""
        with self._lock:
            worker = self._worker
            return {
                "dropped": self.dropped,
                "delivered": self.delivered,
                "stream_errors": self.stream_errors,
                "update_failures": dict(self.update_failures),
                "closed": self._closed,
                "queue_size": self._queue.qsize(),
                "worker_alive": bool(worker is not None and worker.is_alive()),
            }

    def _build_result(
        self,
        *,
        service: str,
        host: str,
        port: int,
        method: str,
        instance_type: str,
        started_at: float,
        success: bool,
        ret_code: int | None = None,
        timeout: bool = False,
        tool_name: str = "",
        http_status: int = 0,
        completed_at: float | None = None,
        delay_ns: int | None = None,
        started_ns: int | None = None,
        ret_status: int | None = None,
        called_instance: Instance | None = None,
    ):
        if not service or not host:
            return None
        if ret_status is None:
            status = RetStatus.RetSuccess if success else (
                RetStatus.RetTimeout if timeout else RetStatus.RetFail
            )
        else:
            status = ret_status
        if started_ns is not None:
            delay_ns_value = max(1, time.monotonic_ns() - started_ns)
            delay_ms = delay_ns_value // 1_000_000
        else:
            delay_ns_value = delay_ns
            delay_ms = (delay_ns_value // 1_000_000 if delay_ns_value is not None
                        else max(0, int((time.monotonic() - started_at) * 1000)))
        if completed_at is None:
            completed_at = time.time()
        return ServiceCallResult(
            called_instance=called_instance,
            ret_status=status,
            ret_code=ret_code,
            delay=delay_ms,
            method=method,
            caller_service=(
                ServiceInfo(namespace=self.namespace, service=self.caller_service)
                if self.caller_service else None
            ),
            caller_ip=self.caller_ip or None,
            labels=self.labels or None,
            instance_type=instance_type,
            namespace=self.namespace,
            service=service,
            host=host,
            port=port,
            tool_name=tool_name or "",
            http_status=http_status or 0,
            completed_at=completed_at,
            delay_ns=delay_ns_value,
        )

    def _ensure_worker(self):
        with self._lock:
            if self._worker is None and not self._closed:
                worker = threading.Thread(
                    target=self._run_worker,
                    name="polaris-ai-call-reporter",
                    daemon=True,
                )
                self._worker = worker
                worker.start()
            return self._worker

    def submit(self, result) -> bool:
        """Enqueue one result without blocking the caller."""
        if result is None:
            return False
        worker = self._ensure_worker()
        if worker is None:
            self._count_dropped()
            return False
        with self._lock:
            if self._closed:
                self._count_dropped()
                return False
            try:
                self._queue.put_nowait(result)
                return True
            except queue.Full:
                self._count_dropped()
        self.logger.warning_throttled(
            "call-report-queue-full",
            "Polaris call report queue is full; dropping result (dropped=%d)",
            self.dropped,
        )
        return False

    def _run_worker(self):
        try:
            while True:
                try:
                    item = self._queue.get(timeout=0.1)
                except queue.Empty:
                    if self._closed:
                        return
                    continue
                try:
                    if item is _STOP:
                        return
                    self._deliver(item)
                finally:
                    self._queue.task_done()
        finally:
            loop = self._async_loop
            self._async_loop = None
            if loop is not None:
                try:
                    pending = [task for task in asyncio.all_tasks(loop)
                               if not task.done()]
                    for task in pending:
                        task.cancel()
                    if pending:
                        loop.run_until_complete(asyncio.gather(
                            *pending, return_exceptions=True,
                        ))
                    loop.run_until_complete(loop.shutdown_asyncgens())
                    loop.run_until_complete(loop.shutdown_default_executor())
                finally:
                    loop.close()

    def _worker_loop(self):
        if self._async_loop is None:
            self._async_loop = asyncio.new_event_loop()
        return self._async_loop

    def _deliver(self, result):
        try:
            sync_update = getattr(self.consumer, "sync_update_service_call_result", None)
            if callable(sync_update):
                sync_update(result)
            else:
                loop = self._worker_loop()
                loop.run_until_complete(
                    self.consumer.async_update_service_call_result(result)
                )
            with self._lock:
                self.delivered += 1
        except Exception as error:
            key = type(error).__name__
            with self._lock:
                self.update_failures[key] = self.update_failures.get(key, 0) + 1
            self.logger.warning_throttled(
                ("call-report-failure", key),
                "Failed to report call result (%s): %s", key, error,
            )

    def close(self, timeout: float = 1.0) -> bool:
        """Stop accepting results and drain the queue for at most ``timeout``."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            self._closed = True
            worker = self._worker
            stop_placed = self._stop_placed
        if worker is None:
            return True
        if worker.is_alive() and not stop_placed:
            while True:
                try:
                    self._queue.put_nowait(_STOP)
                except queue.Full:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.005)
                else:
                    with self._lock:
                        self._stop_placed = True
                    break
        worker.join(max(0.0, deadline - time.monotonic()))
        drained = not worker.is_alive() and self._queue.empty()
        if not drained:
            snapshot = self.stats()
            self.logger.warning(
                "Polaris call reporter did not drain within %.1fs: remaining=%d dropped=%d "
                "streamErrors=%d updateFailures=%s",
                timeout, snapshot["queue_size"], snapshot["dropped"],
                snapshot["stream_errors"], snapshot["update_failures"],
            )
        else:
            snapshot = self.stats()
            self.logger.debug(
                "Polaris call reporter closed: delivered=%d dropped=%d streamErrors=%d "
                "updateFailures=%s",
                snapshot["delivered"], snapshot["dropped"],
                snapshot["stream_errors"], snapshot["update_failures"],
            )
        return drained

    async def report(
        self,
        *,
        service: str,
        host: str,
        port: int,
        method: str,
        instance_type: str,
        started_at: float,
        success: bool,
        ret_code: int | None = None,
        timeout: bool = False,
        tool_name: str = "",
        http_status: int = 0,
        completed_at: float | None = None,
        delay_ns: int | None = None,
        started_ns: int | None = None,
        ret_status: int | None = None,
        called_instance: Instance | None = None,
    ):
        result = self._build_result(
            service=service,
            host=host,
            port=port,
            method=method,
            instance_type=instance_type,
            started_at=started_at,
            success=success,
            ret_code=ret_code,
            timeout=timeout,
            tool_name=tool_name,
            http_status=http_status,
            completed_at=completed_at,
            delay_ns=delay_ns,
            started_ns=started_ns,
            ret_status=ret_status,
            called_instance=called_instance,
        )
        self.submit(result)

    def report_sync(
        self,
        *,
        service: str,
        host: str,
        port: int,
        method: str,
        instance_type: str,
        started_at: float,
        success: bool,
        ret_code: int | None = None,
        timeout: bool = False,
        tool_name: str = "",
        http_status: int = 0,
        completed_at: float | None = None,
        delay_ns: int | None = None,
        started_ns: int | None = None,
        ret_status: int | None = None,
    ):
        """Submit one synchronous framework call without blocking."""
        result = self._build_result(
            service=service,
            host=host,
            port=port,
            method=method,
            instance_type=instance_type,
            started_at=started_at,
            success=success,
            ret_code=ret_code,
            timeout=timeout,
            tool_name=tool_name,
            http_status=http_status,
            completed_at=completed_at,
            delay_ns=delay_ns,
            started_ns=started_ns,
            ret_status=ret_status,
        )
        self.submit(result)
