"""Offline historical qualification of the one previously approved CN capture.

No provider, broker, database or configuration access. This tool cannot stage
data, generate permissions, or produce an observation. It validates the stored
snapshot against its original capture date, not against a forged current clock.
"""

import argparse
import hashlib
import json
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from autoaxe.domain.canonical import strict_json
from autoaxe.domain.fedwatch import URL, validate_candidate

PINS = {
    "fedwatch-cn-live-result.json": (
        "239897b68c62d121b453dec0ff1358e9172c6629fc725f94710f4e63f2d2d85a"
    ),
    "fedwatch-cn-live-attempt.json": (
        "57d9b2968664ab9787c0f5367cbb6eb6b7724910ceb331d5bba231915f5d89d8"
    ),
    "fedwatch-reference/daily/2026-12-07.json": (
        "97e031bcecce62e0549a1924e3b9302eb59eca3e57edd738739853c110617d34"
    ),
}
CAPTURE_DAY = "2026-12-07"
MAX_BYTES = 100_000
RANGE = re.compile(r"([0-9]{1,4})\s*[-–]\s*([0-9]{1,4})(?:\s+\((Current)\))?")


def _read_pinned(directory: Path, relative: str, digest: str) -> dict[str, Any]:
    # Read only the three exact named artifacts; no discovery or recursive scan.
    with (directory / relative).open("rb") as file:
        raw = file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("historical proof digest mismatch")
    obj = strict_json(raw.decode("utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("invalid historical proof object")
    return obj


def _range(raw: Any) -> tuple[int, int, bool]:
    match = RANGE.fullmatch(raw) if isinstance(raw, str) else None
    if match is None:
        raise ValueError("invalid historical target range")
    return int(match[1]), int(match[2]), match[3] is not None


def _check_snapshot(
    candidate: dict[str, Any], audit: dict[str, Any], daily: dict[str, Any]
) -> dict[str, Any]:
    captured = datetime.fromisoformat(daily["scrape_time"])
    attempted = datetime.fromisoformat(audit["attempt_utc"])
    if (
        captured.utcoffset() != timedelta(0)
        or attempted.utcoffset() != timedelta(0)
        or captured.date().isoformat() != CAPTURE_DAY
        or daily["snapshot_date"] != CAPTURE_DAY
        or abs(captured - attempted) > timedelta(seconds=120)
        or daily["source_url"] != URL
        or daily["num_meetings"] != 8
        or audit["portal"] != "cn"
        or audit["capture_ok"] is not True
        or audit["diagnostics"]["checkpoint"] != "complete"
        or audit["diagnostics"]["completed_meetings"] != 8
        or audit["error_class"] != "none"
        or audit["cause_class"] != "none"
        or "captured_at" in candidate["details"]
    ):
        raise ValueError("inconsistent historical capture provenance")

    # The production domain validator establishes original-day horizon, bounds,
    # rounding, continuity, summary, source time null and nontrading policy.
    # It does not check current grant or authorize a new live observation.
    validate_candidate(candidate, captured.date())
    details = candidate["details"]
    current = (details["current_lower_bp"], details["current_upper_bp"])
    normalized = details["meetings"]
    observed = daily["meetings"]
    if len(normalized) != 8 or len(observed) != 8:
        raise ValueError("incomplete historical meeting set")
    bins = 0
    for original, meeting in zip(observed, normalized, strict=True):
        if original["meeting_date"] != meeting["meeting_date"]:
            raise ValueError("historical meeting identity mismatch")
        raw_rows = original["rate_probabilities"]
        rows = meeting["probabilities"]
        if len(raw_rows) != len(rows) or _range(original["current_target"]) != (*current, False):
            raise ValueError("historical target identity mismatch")
        markers = 0
        for raw, row in zip(raw_rows, rows, strict=True):
            low, high, marked = _range(raw["range"])
            if (
                (low, high) != (row["lower_bp"], row["upper_bp"])
                or marked != ((low, high) == current)
                or Decimal(raw["now"]) != Decimal(row["probability"])
            ):
                raise ValueError("historical probability identity mismatch")
            markers += int(marked)
            bins += 1
        if markers != 1:
            raise ValueError("missing historical current target marker")
    if bins != 48:
        raise ValueError("incomplete historical target set")
    # Metadata only; no provider probabilities, raw text, session URLs, paths
    # or importable candidate. A historical proof is never a current grant.
    return {
        "source_id": "cme_fedwatch",
        "evidence_scope": "historical_local_capture",
        "captured_at_utc": captured.isoformat(),
        "meetings": len(normalized),
        "bins": bins,
        "source_event_at_present": False,
        "automated_trading_allowed": False,
        "historical_proof_valid": True,
        "current_source_rights": "unverified",
        "live_replay_authorized": False,
        "network_access": False,
        "database_write": False,
        "broker_request": False,
    }


def audit_capture(directory: Path) -> dict[str, Any]:
    candidate, audit, daily = [
        _read_pinned(directory, relative, digest) for relative, digest in PINS.items()
    ]
    report = _check_snapshot(candidate, audit, daily)
    report["artifact_sha256"] = dict(PINS)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = audit_capture(args.capture_dir)
    except (OSError, ValueError, TypeError, KeyError, InvalidOperation, OverflowError):
        # Do not disclose path contents, private values or raw exception data.
        raise SystemExit(
            "historical capture audit refused: missing or invalid pinned proof"
        ) from None
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
