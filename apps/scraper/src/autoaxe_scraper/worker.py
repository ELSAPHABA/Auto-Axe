"""One-shot, lease-fenced scraper worker; no DB or provider credentials.

The generic worker deliberately excludes the dedicated DOUGHCON collector and
browser-only SEIBro. Fixture parsers remain unverified against provider DOM.
"""

import argparse
import http.client
import json
import multiprocessing
import os
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from autoaxe_scraper.parsers import SchemaChanged
from autoaxe_scraper.reviewed_dom import DOMContract, load_contract, parse_reviewed
from autoaxe_scraper.transport import (
    ProviderHTTPError,
    SourceBlocked,
    fetch_cnn_fear_greed,
)

HTTP_SOURCES = frozenset({"cnn", "dramexchange", "toss", "cme_fedwatch", "cme_fedwatch_archive"})
BROKER_PATH = "/internal/v1/scrape/jobs"
MAX_BROKER_BYTES = 262_144
JOB_BUDGET_SECONDS = 25
# One reviewed FedWatch iframe may render for up to 180 s, followed by eight
# distinct meeting tabs. Keep the outer process alive for that bounded flow.
FEDWATCH_JOB_BUDGET_SECONDS = 720
FEDWATCH_LEASE_HEARTBEAT_SECONDS = 10


class BrokerError(RuntimeError):
    pass


class Broker(Protocol):
    def post(self, path: str, data: dict[str, Any]) -> Any: ...


class TLSBroker:
    def __init__(self, host: str, port: int, ca: str, cert: str, key: str) -> None:
        if not host or any(c in host for c in "/@?#\\") or not 1 <= port <= 65535:
            raise ValueError("invalid broker address")
        self.host = host
        self.port = port
        self.context = ssl.create_default_context(cafile=ca)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(certfile=cert, keyfile=key)

    def post(self, path: str, data: dict[str, Any]) -> Any:
        payload = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
        if len(payload) > MAX_BROKER_BYTES:
            raise BrokerError("broker request too large")
        conn = http.client.HTTPSConnection(
            self.host, port=self.port, context=self.context, timeout=4
        )
        try:
            conn.request(
                "POST",
                path,
                body=payload,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                },
            )
            response = conn.getresponse()
            if response.status != 200:
                raise BrokerError(f"broker rejected request ({response.status})")
            media = response.getheader("content-type", "").split(";", 1)[0].lower()
            if (
                media != "application/json"
                or response.getheader("content-encoding", "identity") != "identity"
            ):
                raise BrokerError("unexpected broker response encoding")
            raw = response.read(MAX_BROKER_BYTES + 1)
            if len(raw) > MAX_BROKER_BYTES:
                raise BrokerError("broker response too large")
            return json.loads(raw)
        finally:
            conn.close()


@dataclass(frozen=True)
class Job:
    job_id: str
    source_id: str
    job_nonce: str
    lease_token: str
    deadline_at: datetime
    lease_expires_at: datetime
    permission_version: int

    @classmethod
    def parse(cls, data: Any, source: str) -> "Job":
        expected = {
            "job_id",
            "source_id",
            "adapter_version",
            "schema_version",
            "params",
            "job_nonce",
            "lease_token",
            "deadline_at",
            "lease_expires_at",
            "permission_version",
        }
        if (
            not isinstance(data, dict)
            or set(data) != expected
            or source not in HTTP_SOURCES
            or data["source_id"] != source
            or type(data["adapter_version"]) is not int
            or data["adapter_version"] != 1
            or type(data["schema_version"]) is not int
            or data["schema_version"] != 1
            or data["params"] != {}
            or type(data["permission_version"]) is not int
            or data["permission_version"] < 1
        ):
            raise BrokerError("invalid broker job schema")
        try:
            job_id = str(UUID(data["job_id"]))
            deadline = datetime.fromisoformat(data["deadline_at"])
            expiry = datetime.fromisoformat(data["lease_expires_at"])
            if not datetime.now(UTC) < expiry <= deadline:
                raise ValueError("expired lease")
            for name in ("job_nonce", "lease_token"):
                token = data[name]
                if not isinstance(token, str) or not token.isascii() or not 10 <= len(token) <= 256:
                    raise ValueError("invalid lease credential")
        except (TypeError, ValueError, AttributeError) as exc:
            raise BrokerError("invalid job id, time or lease credential") from exc
        return cls(
            job_id,
            source,
            data["job_nonce"],
            data["lease_token"],
            deadline,
            expiry,
            data["permission_version"],
        )

    def credentials(self) -> dict[str, str]:
        return {"job_nonce": self.job_nonce, "lease_token": self.lease_token}


def run_once(
    broker: Broker,
    source: str,
    *,
    contract: DOMContract | None = None,
    fixture_parser: Callable[[str, str], Any] | None = None,
) -> str:
    """Claim one exact source; all failures abandon the lease without ingest."""
    if source not in HTTP_SOURCES:
        raise BrokerError("source unavailable to generic HTTP worker")
    if source == "toss" and os.environ.get("AUTOAXE_TOSS_EGRESS_VERIFIED") != "1":
        raise BrokerError("restricted browser egress not verified")
    if (
        source == "cme_fedwatch_archive"
        and os.environ.get("AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED") != "1"
    ):
        raise BrokerError("restricted archive egress not verified")
    if source in {"cnn", "toss", "cme_fedwatch_archive"} and (
        contract is not None or fixture_parser is not None
    ):
        raise BrokerError("source uses a fixed dedicated adapter")
    if source == "dramexchange" and (contract is None) == (fixture_parser is None):
        raise BrokerError("reviewed DOM contract required; fixtures must be injected explicitly")
    if source == "cme_fedwatch" and (contract is None or fixture_parser is not None):
        raise BrokerError("reviewed FedWatch contract required")
    if source == "cme_fedwatch" and os.environ.get("AUTOAXE_FEDWATCH_EGRESS_VERIFIED") != "1":
        raise BrokerError("restricted FedWatch egress not verified")
    if source == "cme_fedwatch":
        # V6 discovers meeting targets from the rendered DOM, so an empty
        # fixed-target list is valid only for the reviewed native contract.
        # Keep the older probabilities-tab / fixed-target gate for old flows.
        if contract is None or contract.render_mode != "dynamic":
            raise BrokerError("reviewed FedWatch browser and probabilities tab required")
        if contract.native_redirect_flow:
            if (
                not contract.grouped_current_view
                or set(contract.selectors)
                != {"iframe", "root", "table", "meeting_tabs", "meeting_date"}
                or contract.current_probability_header != "NOW *"
                or contract.session_path != "/User/QuikStrikeView.aspx"
            ):
                raise BrokerError("reviewed FedWatch native meeting contract required")
        elif "probabilities_tab" not in contract.selectors and not contract.meeting_targets:
            raise BrokerError("reviewed FedWatch browser and probabilities tab required")
    if contract is not None:
        contract.check(source)
    data = broker.post(BROKER_PATH + "/claim", {"source_id": source, "lease_seconds": 30})
    if data is None:
        return "idle"
    job = Job.parse(data, source)
    if contract is not None:
        contract.check(source, job.permission_version)
    path = f"{BROKER_PATH}/{job.job_id}"
    heartbeat_failed = threading.Event()

    def permit() -> None:
        if heartbeat_failed.is_set():
            raise BrokerError("FedWatch broker lease heartbeat failed")
        if contract is not None:
            contract.check(source, job.permission_version)
        if datetime.now(UTC) >= job.deadline_at:
            raise BrokerError("job deadline expired")
        if broker.post(path + "/heartbeat", job.credentials()) != {"status": "leased"}:
            raise BrokerError("lease no longer valid")

    # Fixed-source readers recheck their active lease around I/O. Only Toss may
    # render a recognized successful HTML response; HTTP errors never trigger
    # browser fallback. No redirects, arbitrary URLs or provider credentials.
    try:
        if source == "cnn" and fixture_parser is None:
            parsed = fetch_cnn_fear_greed(permit=permit)
        elif source == "toss":
            from autoaxe_scraper.toss_browser import fetch_toss_two_year

            parsed = fetch_toss_two_year(permit=permit)
        elif source == "cme_fedwatch":
            from autoaxe_scraper.fedwatch import fetch_fedwatch

            assert contract is not None
            stop_heartbeat = threading.Event()

            def keep_lease_alive() -> None:
                # The browser can legitimately be idle while its iframe
                # renders. Without an independent heartbeat, the 30 s broker
                # lease expires before the reviewed 180 s render allowance.
                while not stop_heartbeat.wait(FEDWATCH_LEASE_HEARTBEAT_SECONDS):
                    try:
                        response = broker.post(path + "/heartbeat", job.credentials())
                        if response != {"status": "leased"}:
                            heartbeat_failed.set()
                            return
                    except Exception:  # noqa: BLE001 - no provider/lease details in logs
                        heartbeat_failed.set()
                        return

            keepalive = threading.Thread(target=keep_lease_alive, daemon=True)
            keepalive.start()
            try:
                parsed = fetch_fedwatch(contract, permit=permit)
                parsed = {
                    **parsed,
                    "details": {**parsed["details"], "captured_at": datetime.now(UTC).isoformat()},
                }
            finally:
                stop_heartbeat.set()
                keepalive.join(5)
        elif source == "cme_fedwatch_archive":
            from autoaxe_scraper.fedwatch_archive import fetch_archive

            parsed = fetch_archive(permit=permit)
        else:
            from autoaxe_scraper.dram_fetcher import fetch_dramexchange_html

            html = fetch_dramexchange_html(permit=permit)
            if contract is not None:
                parsed = parse_reviewed(contract, html)
            else:
                assert fixture_parser is not None
                parsed = fixture_parser(source, html)
    except (
        ProviderHTTPError,
        SourceBlocked,
        SchemaChanged,
        OSError,
        http.client.HTTPException,
    ) as exc:
        failure: dict[str, Any] = {**job.credentials(), "source_id": source}
        if isinstance(exc, ProviderHTTPError):
            failure.update(reason="http", http_status=exc.status)
            if exc.retry_header:
                # Oversized or malformed retry instructions fail closed by
                # reporting a schema failure rather than truncating the delay.
                if len(exc.retry_header) > 128 or not exc.retry_header.isascii():
                    failure = {**job.credentials(), "source_id": source, "reason": "schema"}
                else:
                    failure["retry_header"] = exc.retry_header
        else:
            failure["reason"] = (
                "schema" if isinstance(exc, (SourceBlocked, SchemaChanged)) else "transport"
            )
        if broker.post(path + "/failure", failure) != {"status": "failed"}:
            raise BrokerError("failure was not recorded") from exc
        return "failed"
    candidates = parsed if isinstance(parsed, list) else [parsed]
    permit()
    response = broker.post(
        path + "/result",
        {**job.credentials(), "source_id": source, "adapter_version": 1, "candidates": candidates},
    )
    if response not in ({"status": "quarantined"}, {"status": "duplicate"}):
        raise BrokerError("broker did not quarantine candidate")
    return str(response["status"])


def _child(source: str) -> None:
    try:
        contract = (
            None if source in {"cnn", "toss", "cme_fedwatch_archive"} else load_contract(source)
        )
        broker = TLSBroker(
            os.environ["AUTOAXE_SCRAPE_BROKER_HOST"],
            int(os.environ.get("AUTOAXE_SCRAPE_BROKER_PORT", "8443")),
            os.environ["AUTOAXE_SCRAPE_BROKER_CA"],
            os.environ["AUTOAXE_SCRAPER_CERT"],
            os.environ["AUTOAXE_SCRAPER_KEY"],
        )
        result = run_once(broker, source, contract=contract)
        print(f"scraper: {result}", flush=True)
        if result == "failed":
            raise SystemExit(1)
    except Exception:
        # Provider pages, credentials and arbitrary exception details must not
        # leak into logs. A failed job is fenced by its existing lease expiry.
        print("scraper: collection failed", flush=True)
        raise SystemExit(1) from None


def run_bounded(source: str) -> int:
    # A child process bounds DNS, TLS, slow responses and parser CPU together;
    # socket timeouts alone would not stop a slow-drip response or DNS stall.
    child = multiprocessing.get_context("spawn").Process(target=_child, args=(source,))
    child.start()
    # Reviewed meeting-tab flow may visit several distinct form postbacks.
    # Each click refreshes the broker lease, the outer process remains bounded.
    child.join(FEDWATCH_JOB_BUDGET_SECONDS if source == "cme_fedwatch" else JOB_BUDGET_SECONDS)
    if child.is_alive():
        child.kill()
        child.join()
        print("scraper: job budget exceeded", flush=True)
        return 1
    return child.exitcode or 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Isolated HTTP scrape worker")
    parser.add_argument("source", choices=sorted(HTTP_SOURCES))
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    while True:
        status = run_bounded(args.source)
        if not args.daemon:
            raise SystemExit(status)
        # Poll only the broker, never the provider without a new fenced lease.
        time.sleep(60)


if __name__ == "__main__":
    main()
