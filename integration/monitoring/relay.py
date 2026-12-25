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

"""Forward v2 monitoring batches to Pushgateway and persist accepted receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import signal
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger("polaris.monitoring.relay")

GROUP_PATH = "/metrics/job/polaris-client/callee_instance_type/"
LEGACY_PATH = "/metrics/job/polaris-client/instance"
VERSION_HEADER = "X-Polaris-Metrics-Version"
CONTEXT_HEADER = "X-Polaris-Metrics-SDK-Context-ID"
BATCH_HEADER = "X-Polaris-Metrics-Batch-ID"
MINUTE_HEADER = "X-Polaris-Metrics-Completed-Minute"
RECEIPT_HEADER = "X-Polaris-Metrics-Accepted-Batch-ID"
MAX_BODY = 16 << 20


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _write_atomic(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def _json_bytes(value) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")


class PushRelay:
    """Validate, forward and record idempotent v2 Pushgateway batches."""

    def __init__(
        self,
        upstream_address: str,
        run_dir: Path,
        *,
        token: str = "",
        timeout: float = 3.0,
    ):
        upstream = urlsplit(upstream_address.strip())
        if (
            upstream.scheme not in ("http", "https")
            or not upstream.hostname
            or upstream.username is not None
            or upstream.password is not None
            or upstream.query
            or upstream.fragment
        ):
            raise ValueError(
                "pushgateway must be an HTTP(S) base address without "
                "credentials, query, or fragment"
            )
        if timeout <= 0:
            raise ValueError("relay timeout must be positive")
        self.upstream = upstream_address.strip().rstrip("/")
        self.run_dir = Path(run_dir).resolve()
        self.token = token
        self.timeout = timeout
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirect(),
        )
        self._lock = threading.RLock()
        self._records: dict[tuple[str, str, str], dict] = {}
        (self.run_dir / "push-receipts").mkdir(parents=True, exist_ok=True)

    def _upstream_url(self, instance_type: str) -> str:
        return f"{self.upstream}{GROUP_PATH}{instance_type}"

    def _forward(self, headers: dict[str, str], instance_type: str, body: bytes):
        request_headers = {
            "Content-Type": headers.get("content-type", "text/plain"),
            VERSION_HEADER: headers.get(VERSION_HEADER.lower(), ""),
            CONTEXT_HEADER: headers.get(CONTEXT_HEADER.lower(), ""),
            BATCH_HEADER: headers.get(BATCH_HEADER.lower(), ""),
            MINUTE_HEADER: headers.get(MINUTE_HEADER.lower(), ""),
        }
        if self.token:
            request_headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(
            self._upstream_url(instance_type),
            data=body,
            headers=request_headers,
            method="PUT",
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                response.read()
                status = response.status
                receipt = response.headers.get(RECEIPT_HEADER, "")
        except urllib.error.HTTPError as error:
            try:
                error.read(64 << 10)
            except Exception:
                pass
            status = error.code
            receipt = error.headers.get(RECEIPT_HEADER, "") if error.headers else ""
        except (urllib.error.URLError, OSError) as error:
            return 502, "", f"gateway delivery failed: {error}"
        if status in (200, 202):
            batch_id = request_headers[BATCH_HEADER]
            if receipt and receipt != batch_id:
                return 502, "", "upstream returned a receipt for a different batch"
            return status, receipt, ""
        if status in (404, 405):
            return 502, "", f"upstream does not serve the metrics endpoint (HTTP {status})"
        if status < 400:
            return 502, "", f"upstream returned unexpected HTTP {status}"
        return status, "", f"upstream returned HTTP {status}"

    def _record_accepted(self, record: dict) -> dict:
        key = (
            record["callee_instance_type"],
            record["sdk_context_id"],
            record["batch_id"],
        )
        with self._lock:
            previous = self._records.get(key)
            if previous is not None:
                if (
                    previous["completed_minute"] != record["completed_minute"]
                    or previous["prometheus_text"] != record["prometheus_text"]
                ):
                    raise RuntimeError("batch key already recorded for different metrics")
                return previous
            digest = hashlib.sha256(
                "\n".join(key).encode("utf-8")
            ).hexdigest()
            receipt_path = self.run_dir / "push-receipts" / f"{digest}.json"
            _write_atomic(receipt_path, _json_bytes(record))
            accepted = {
                "sdk_context_id": record["sdk_context_id"],
                "batch_id": record["batch_id"],
                "completed_minute": record["completed_minute"],
                "callee_instance_type": record["callee_instance_type"],
                "gateway_status": record["gateway_status"],
                "gateway_receipt": record["gateway_receipt"],
            }
            _write_atomic(
                self.run_dir / f"push-{record['callee_instance_type']}.accepted.json",
                _json_bytes(accepted),
            )
            self._records[key] = record
            return record

    def handle(self, method: str, path: str, headers, body: bytes):
        """Handle one relay request and return status, headers and body."""
        header_map = {key.lower(): value for key, value in headers.items()}
        parsed = urlsplit(path)
        clean_path = parsed.path
        if (
            clean_path.startswith(LEGACY_PATH + "/")
            or clean_path.startswith(LEGACY_PATH + "@base64/")
        ):
            if method.upper() in ("POST", "PUT", "DELETE"):
                logger.warning("Rejected legacy v1 metrics path: %s", clean_path)
                return 410, {}, (
                    b"legacy v1 metrics path is not accepted; configure reportVersion 2"
                )
            return 405, {}, b""
        if method.upper() != "PUT":
            return 405, {}, b""
        if not clean_path.startswith(GROUP_PATH):
            return 404, {}, b""
        instance_type = clean_path[len(GROUP_PATH):]
        if instance_type not in ("agent", "mcp") or parsed.query:
            return 400, {}, b"invalid v2 batch path"
        batch_id = header_map.get(BATCH_HEADER.lower(), "")
        context_id = header_map.get(CONTEXT_HEADER.lower(), "")
        try:
            minute = int(header_map.get(MINUTE_HEADER.lower(), ""))
        except (TypeError, ValueError):
            return 400, {}, b"invalid completed minute"
        if (
            header_map.get(VERSION_HEADER.lower()) != "2"
            or not batch_id
            or not context_id
            or minute <= 0
            or minute % 60 != 0
            or not body
            or len(body) > MAX_BODY
        ):
            return 400, {}, b"invalid v2 batch headers or body"
        try:
            prometheus_text = body.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return 400, {}, b"v2 batch body must be UTF-8"
        record = {
            "sdk_context_id": context_id,
            "batch_id": batch_id,
            "completed_minute": minute,
            "callee_instance_type": instance_type,
            "prometheus_text": prometheus_text,
        }
        key = (instance_type, context_id, batch_id)
        with self._lock:
            previous = self._records.get(key)
            if previous is not None:
                if (
                    previous["completed_minute"] != minute
                    or previous["prometheus_text"] != record["prometheus_text"]
                ):
                    return 409, {}, b"batch key already recorded for different metrics"
                status = int(previous["gateway_status"])
                receipt = previous["gateway_receipt"]
                response_headers = {RECEIPT_HEADER: receipt} if receipt else {}
                return status, response_headers, _json_bytes({
                    "accepted_batch_id": receipt,
                    "batch_id": batch_id,
                })

            status, receipt, error = self._forward(header_map, instance_type, body)
            if error:
                logger.warning("%s push failed: %s", instance_type, error)
                return status, {}, error.encode("utf-8")
            record["gateway_status"] = status
            record["gateway_receipt"] = receipt
            try:
                stored = self._record_accepted(record)
            except Exception as error:
                logger.error("recording %s batch failed: %s", instance_type, error)
                return 503, {}, b"cannot record accepted gateway batch"
            receipt = stored["gateway_receipt"]
            response_headers = {RECEIPT_HEADER: receipt} if receipt else {}
            return status, response_headers, _json_bytes({
                "accepted_batch_id": receipt,
                "batch_id": batch_id,
            })


class _RelayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        logger.debug(fmt, *args)

    def _handle(self):
        relay = self.server.relay
        length_text = self.headers.get("Content-Length", "0")
        try:
            length = int(length_text)
        except ValueError:
            self.send_error(400, "invalid Content-Length")
            return
        if length < 0 or length > MAX_BODY:
            self.send_error(413, "request body too large")
            return
        body = self.rfile.read(length) if length else b""
        status, response_headers, response_body = relay.handle(
            self.command, self.path, self.headers, body,
        )
        self.send_response(status)
        for key, value in response_headers.items():
            self.send_header(key, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response_body)))
        self.end_headers()
        if response_body:
            self.wfile.write(response_body)

    do_PUT = _handle
    do_POST = _handle
    do_DELETE = _handle


def create_relay_server(relay: PushRelay, host: str = "127.0.0.1", port: int = 0):
    server = ThreadingHTTPServer((host, port), _RelayHandler)
    server.daemon_threads = True
    server.relay = relay
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Forward v2 monitoring batches to Pushgateway and record receipts"
    )
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument(
        "--pushgateway-address",
        default=os.getenv("POLARIS_PUSHGATEWAY_ADDRESS", ""),
    )
    parser.add_argument("--token", default=os.getenv("PUSHGATEWAY_TOKEN", ""))
    parser.add_argument("--timeout", type=float, default=3.0)
    args = parser.parse_args(argv)
    if not args.pushgateway_address:
        raise SystemExit("--pushgateway-address or POLARIS_PUSHGATEWAY_ADDRESS is required")
    if args.timeout <= 0:
        raise SystemExit("--timeout must be positive")
    logging.basicConfig(
        level=os.getenv("POLARIS_MONITORING_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    relay = PushRelay(
        args.pushgateway_address,
        args.run_dir,
        token=args.token,
        timeout=args.timeout,
    )
    server = create_relay_server(relay)
    host, port = server.server_address[:2]
    address = f"http://{host}:{port}"
    _write_atomic(args.run_dir / "push-relay.address", (address + "\n").encode("ascii"))
    print(f"Push relay ready at {address}", flush=True)

    def stop(*_args):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
