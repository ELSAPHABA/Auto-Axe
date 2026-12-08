"""One-time, SHA-pinned 2026-12-08 CME CN capture -> existing mTLS quarantine.

This does not fetch CME, connect to Postgres, create source grants, record
reviews or promote data. Its only write is a lease-fenced submission to the
already-approved private broker. No automatic retry or provider fallback.
It is intentionally scoped to ONE previously verified captured artifact,
not a generic user-supplied FedWatch price uploader.
"""

import argparse
import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from autoaxe_scraper.worker import BROKER_PATH, Job, TLSBroker

SOURCE = "cme_fedwatch"
SID = "US_FED_RATE_PROBABILITY"
CAPTURE_SHA = "239897b68c62d121b453dec0ff1358e9172c6629fc725f94710f4e63f2d2d85a"
AUDIT_SHA = "57d9b2968664ab9787c0f5367cbb6eb6b7724910ceb331d5bba231915f5d89d8"
DAILY_SHA = "97e031bcecce62e0549a1924e3b9302eb59eca3e57edd738739853c110617d34"
MAX_CAPTURE_AGE = timedelta(hours=24)


def _read(path: Path, digest: str) -> dict[str, Any]:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("CME capture proof digest mismatch")
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise ValueError("CME capture proof must be an object")
    return obj


def pinned_capture(
    directory: Path, *, now: datetime | None = None
) -> tuple[dict[str, Any], datetime]:
    """Validate the exact previously captured result and audit; no network."""
    if (now := now or datetime.now(UTC)).tzinfo is None:
        raise ValueError("timezone-aware clock required")
    candidate = _read(directory / "fedwatch-cn-live-result.json", CAPTURE_SHA)
    audit = _read(directory / "fedwatch-cn-live-attempt.json", AUDIT_SHA)
    daily = _read(directory / "fedwatch-reference/daily/2026-12-07.json", DAILY_SHA)
    if (
        set(candidate)
        != {
            "series_id",
            "value",
            "source_event_at",
            "quality",
            "automated_trading_allowed",
            "details",
        }
        or candidate["series_id"] != SID
        or candidate["source_event_at"] is not None
        or candidate["quality"] != "manual_review_required"
        or candidate["automated_trading_allowed"] is not False
        or audit.get("portal") != "cn"
        or audit.get("capture_ok") is not True
        or audit.get("diagnostics", {}).get("checkpoint") != "complete"
        or audit["diagnostics"].get("completed_meetings") != 8
        or daily.get("source_url") != "https://www.cmegroup.cn/fed-watch/"
        or daily.get("num_meetings") != 8
        or daily.get("snapshot_date") != "2026-12-07"
    ):
        raise ValueError("wrong CME FedWatch source, result or review status")
    captured = datetime.fromisoformat(daily["scrape_time"])
    attempted = datetime.fromisoformat(audit["attempt_utc"])
    if (
        captured.tzinfo is None
        or attempted.tzinfo is None
        or not timedelta() <= now - captured <= MAX_CAPTURE_AGE
        or abs((captured - attempted).total_seconds()) > 120
        or captured.date().isoformat() != daily["snapshot_date"]
    ):
        raise ValueError("CME capture is expired, in the future, or inconsistent")
    details = candidate["details"]
    meetings = details["meetings"]
    observed = daily["meetings"]
    if (
        len(meetings) != 8
        or len(observed) != 8
        or details["current_lower_bp"] != 375
        or details["current_upper_bp"] != 400
        or [row["meeting_date"] for row in meetings] != [row["meeting_date"] for row in observed]
        or [row["meeting_date"] for row in meetings]
        != sorted({row["meeting_date"] for row in meetings})
        or meetings[0]["meeting_date"] < now.date().isoformat()
    ):
        raise ValueError("unexpected or expired CME meeting schedule")
    total_bins = 0
    for observed_meeting, normalized in zip(observed, meetings, strict=True):
        original_probs = observed_meeting["rate_probabilities"]
        current_probs = normalized["probabilities"]
        total_bins += len(current_probs)
        if (
            len(original_probs) != len(current_probs)
            or any(
                Decimal(source["now"]) != Decimal(candidate_row["probability"])
                for source, candidate_row in zip(original_probs, current_probs, strict=True)
            )
            or abs(sum((Decimal(row["probability"]) for row in current_probs), Decimal()) - 100)
            > Decimal("0.5")
        ):
            raise ValueError("CME capture bin mismatch or invalid probability total")
    if total_bins != 48:
        raise ValueError("CME capture incomplete")
    try:
        hike = sum(
            (
                Decimal(x["probability"])
                for x in meetings[0]["probabilities"]
                if x["lower_bp"] > details["current_lower_bp"]
            ),
            Decimal(),
        )
        if Decimal(candidate["value"]) != hike:
            raise ValueError("CME next meeting summary mismatch")
    except (InvalidOperation, KeyError, TypeError) as exc:
        raise ValueError("malformed CME candidate") from exc
    return candidate, captured


def stage_once(
    broker: TLSBroker, candidate: dict[str, Any], *, captured: datetime | None = None
) -> tuple[str, str | None]:
    """Existing scheduled job and mTLS lease required; quarantine only."""
    if captured is not None:
        if (
            captured.utcoffset() is None
            or not timedelta() <= datetime.now(UTC) - captured <= MAX_CAPTURE_AGE
        ):
            raise ValueError("CME capture expired or future")
        candidate = {
            **candidate,
            "details": {
                **candidate["details"],
                "captured_at": captured.astimezone(UTC).isoformat(),
            },
        }
    lease = broker.post(BROKER_PATH + "/claim", {"source_id": SOURCE, "lease_seconds": 30})
    if lease is None:
        return "no_scheduled_approved_job", None
    job = Job.parse(lease, SOURCE)
    path = f"{BROKER_PATH}/{job.job_id}"
    if broker.post(path + "/heartbeat", job.credentials()) != {"status": "leased"}:
        raise RuntimeError("FedWatch import lease revoked")
    outcome = broker.post(
        path + "/result",
        {
            **job.credentials(),
            "source_id": SOURCE,
            "adapter_version": 1,
            "candidates": [candidate],
        },
    )
    if outcome not in ({"status": "quarantined"}, {"status": "duplicate"}):
        raise RuntimeError("CME broker did not quarantine the captured snapshot")
    return str(outcome["status"]), job.job_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--preflight", action="store_true", help="Verify local proof only; no network"
    )
    mode.add_argument("--execute", action="store_true", help="Stage exactly one approved job")
    parser.add_argument("--capture-dir", type=Path, required=True)
    parser.add_argument(
        "--confirm-capture-sha256",
        choices=(CAPTURE_SHA,),
        help="Explicitly acknowledge the immutable real CN capture digest.",
    )
    args = parser.parse_args()
    candidate, captured = pinned_capture(args.capture_dir)
    if args.preflight:
        print(
            f"FedWatch capture_proof_valid=true; captured_at_utc={captured.isoformat()}; "
            f"meetings={len(candidate['details']['meetings'])}; "
            "database_write=false; broker_request=false"
        )
        return
    if args.confirm_capture_sha256 != CAPTURE_SHA:
        parser.error("explicit --confirm-capture-sha256 is required to stage")
    try:
        broker = TLSBroker(
            os.environ["AUTOAXE_SCRAPE_BROKER_HOST"],
            int(os.environ.get("AUTOAXE_SCRAPE_BROKER_PORT", "8443")),
            os.environ["AUTOAXE_SCRAPE_BROKER_CA"],
            os.environ["AUTOAXE_SCRAPER_CERT"],
            os.environ["AUTOAXE_SCRAPER_KEY"],
        )
        status, job_id = stage_once(broker, candidate, captured=captured)
    except Exception:
        # Never print connection strings, job lease keys, cert paths or provider URLs.
        raise SystemExit("verified CME capture import blocked; inspect broker privately") from None
    if status != "quarantined":
        raise SystemExit("no new quarantined result: " + status)
    print(
        f"FedWatch captured_at_utc={captured.isoformat()}; "
        f"staged_job_id={job_id}; review_status=quarantined; "
        "needs_independent_review=true; operational_data_promoted=false"
    )


if __name__ == "__main__":
    main()
