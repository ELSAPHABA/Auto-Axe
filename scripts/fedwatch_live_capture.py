"""Single opt-in live browser diagnostic; output stays in ignored local cache.

No retries, trade actions, database writes or persistent browser session.
This uses the same normal browser renderer and DOM parser as the worker.
"""

import argparse
import hashlib
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fedwatch_live_probe import CACHE, ENTRIES, reserve

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "scraper" / "src"))

from autoaxe_scraper.fedwatch import frame_url
from autoaxe_scraper.fedwatch_native import fetch_native
from autoaxe_scraper.fedwatch_reference import write_snapshots
from autoaxe_scraper.parsers import SchemaChanged
from autoaxe_scraper.reviewed_dom import load_contract
from autoaxe_scraper.transport import SourceBlocked


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument(
        "--headed", action="store_true", help="Use a visible Chromium window"
    )
    parser.add_argument("--portal", choices=("ko", "cn"), default="ko")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=CACHE / "fedwatch-reference",
        help="Local tracker-shaped daily JSON and cumulative CSV output",
    )
    args = parser.parse_args()
    if not args.execute:
        parser.error("Use --execute to run exactly one browser capture")
    if args.portal == "cn" and os.getenv("AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED") != "1":
        parser.error("CME China portal requires an independently verified egress grant")
    public_path = CACHE / (
        "fedwatch-cn-public-entry.txt"
        if args.portal == "cn"
        else "fedwatch-public-entry.txt"
    )
    if not public_path.is_file():
        parser.error("public entry must be checked first")
    entry = frame_url(public_path.read_text(encoding="utf-8").strip())
    data = json.loads(
        (ROOT / "docs/examples/fedwatch-v6.contract.example.json").read_text()
    )
    data.update(
        source_url=ENTRIES[args.portal],
        frame_url=entry,
        permission_version=1,
        expires_at=(datetime.now(UTC) + timedelta(hours=6)).isoformat(),
        evidence_ref="local-browser-diagnostic",
    )
    raw = json.dumps(data, ensure_ascii=False).encode()
    manifest = CACHE / "fedwatch-live-contract.json"
    manifest.write_bytes(raw)
    os.environ["AUTOAXE_SCRAPE_DOM_CONTRACT"] = str(manifest)
    os.environ["AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256"] = hashlib.sha256(raw).hexdigest()
    contract = load_contract("cme_fedwatch")
    remaining = reserve()
    checks = 0

    def check() -> None:
        nonlocal checks
        checks += 1
        # These are lease/contract checks, not a cap on browser resources.

    print("Starting a single native browser capture; no automatic retry", flush=True)
    success = False
    failure_class = "none"
    failure_reason = "none"
    cause_class = "none"
    diagnostics: dict[str, str | int] = {}
    observed: list[dict[str, object]] = []
    try:
        result = fetch_native(
            contract,
            permit=check,
            diagnostics=diagnostics,
            headless=not args.headed,
            observed_meetings=observed,
        )
        if result.get("series_id") != "US_FED_RATE_PROBABILITY":
            raise RuntimeError("unexpected output series")
        details = result["details"]
        if (
            not isinstance(details, dict)
            or not isinstance(details.get("meetings"), list)
            or not 1 <= len(details["meetings"]) <= 24
            or len(details["meetings"]) != len(observed)
        ):
            raise RuntimeError("incomplete FedWatch meeting distribution")
        # Preserve the reference's daily/DATE.json and historical CSV shape.
        # Never write a snapshot before all meetings pass broker normalization.
        daily, history, rows = write_snapshots(
            observed, args.output_dir, source_url=ENTRIES[args.portal]
        )
        (CACHE / f"fedwatch-{args.portal}-live-result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            "capture_ok=true; "
            f"meetings={len(details['meetings'])}; "
            f"hike_next={result['value']}; fence_checks={checks}; "
            f"csv_rows={rows}; daily={daily}; history={history}",
            flush=True,
        )
        success = True
    except Exception as exc:  # noqa: BLE001 - suppress sensitive browser exception text
        # Do not leak session URL, cookies or browser response contents to the terminal.
        reason = (
            str(exc) if isinstance(exc, (SourceBlocked, SchemaChanged)) else "redacted"
        )
        if len(reason) > 120:
            reason = "redacted"
        failure_class = type(exc).__name__
        failure_reason = reason
        cause_class = type(exc.__cause__).__name__ if exc.__cause__ else "none"
        print(
            f"capture_ok=false; error_class={type(exc).__name__}; "
            f"reason={reason}; cause_class={cause_class}; fence_checks={checks}"
        )
    # Persist only non-sensitive status labels and counts in the ignored cache.
    # No provider response bodies, generated session URLs, or cookies are logged.
    audit = {
        "portal": args.portal,
        "headless": not args.headed,
        "attempt_utc": datetime.now(UTC).isoformat(),
        "capture_ok": success,
        "error_class": failure_class,
        "reason": failure_reason,
        "cause_class": cause_class,
        "fence_checks": checks,
        "diagnostics": diagnostics,
        "local_checks_remaining": remaining,
    }
    (CACHE / f"fedwatch-{args.portal}-live-attempt.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        "diagnostic_checkpoint="
        f"{diagnostics.get('checkpoint', 'unavailable')}; "
        f"flow_phase={diagnostics.get('flow_phase', 'unavailable')}; "
        f"browser_requests={diagnostics.get('request_count', 0)}; "
        f"completed_meetings={diagnostics.get('completed_meetings', 0)}; "
        f"ease_visible={diagnostics.get('ease_visible', 'unavailable')}; "
        f"probability_table_visible={diagnostics.get('probability_table_visible', 'unavailable')}; "
        f"interception_enabled={diagnostics.get('interception_enabled', 'unavailable')}",
        flush=True,
    )
    print("diagnostics=" + json.dumps(diagnostics, ensure_ascii=False), flush=True)
    print(f"local_checks_remaining={remaining}", flush=True)
    if not success:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
