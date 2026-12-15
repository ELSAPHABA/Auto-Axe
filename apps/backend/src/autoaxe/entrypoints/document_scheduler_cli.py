"""Opt-in daemon for official document capture (review required)."""

import argparse
import os
import time
from pathlib import Path

import httpx
import psycopg

from autoaxe.application.document_scheduler import (
    DISCOVERY_SOURCES,
    parse_ir_plan,
    parse_policy_plan,
    scan_once,
)
from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.domain.canonical import strict_json
from autoaxe.domain.policy_decision_scope import NEW_SOURCES
from autoaxe.infrastructure.market_store import PermissionDenied


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-approved", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument(
        "--sources", nargs="+", choices=("boj", "sec_edgar", "nvda_ir", *NEW_SOURCES), required=True
    )
    parser.add_argument("--ciks", nargs="*", default=[])
    parser.add_argument("--policy-plan", type=Path)
    parser.add_argument("--ir-plan", type=Path)
    parser.add_argument(
        "--discover",
        nargs="+",
        choices=DISCOVERY_SOURCES,
        default=[],
        help="opt in to fixed official indices for the selected sources; never promotes data",
    )
    parser.add_argument(
        "--recheck-revisions",
        action="store_true",
        help="revisit one known indexed URL when no new document is available; review only",
    )
    args = parser.parse_args()
    dsn = os.getenv("AUTOAXE_MARKET_RUNTIME_DSN")
    if not args.execute_approved or not dsn:
        parser.error("explicit opt-in and existing runtime DB required")
    if "sec_edgar" in args.sources and (not args.ciks or not os.getenv("AUTOAXE_SEC_CONTACT")):
        parser.error("SEC requires explicit CIKs and contact")
    automatic = set(args.discover)
    if not automatic <= set(args.sources):
        parser.error("discovery sources must be selected in --sources")
    if args.recheck_revisions and not automatic:
        parser.error("revision recheck requires --discover")
    requested = set(args.sources).intersection(NEW_SOURCES) - automatic
    plan = {}
    if requested or args.policy_plan:
        try:
            if args.policy_plan is None:
                raise ValueError("policy plan required")
            with args.policy_plan.open("rb") as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError("policy plan too large")
            plan = parse_policy_plan(strict_json(raw.decode("utf-8")))
            if set(plan) != requested:
                raise ValueError("policy plan must match selected sources")
        except (OSError, ValueError):
            parser.error("valid reviewed policy plan required for selected sources")
    ir_plan: tuple[str, ...] = ()
    if ("nvda_ir" in args.sources and "nvda_ir" not in automatic) or args.ir_plan:
        try:
            if args.ir_plan is None or "nvda_ir" not in args.sources or "nvda_ir" in automatic:
                raise ValueError("issuer plan and source required")
            with args.ir_plan.open("rb") as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError("issuer plan too large")
            ir_plan = parse_ir_plan(strict_json(raw.decode("utf-8")))
        except (OSError, ValueError):
            parser.error("valid reviewed issuer plan required")
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=5) as client:
        while True:
            unavailable = False
            for source in sorted(set(args.sources)):
                try:
                    result = scan_once(
                        dsn,
                        client,
                        source,
                        ciks=tuple(args.ciks),
                        contact=os.environ.get("AUTOAXE_SEC_CONTACT", ""),
                        policy_plan=plan.get(source, ()),
                        ir_plan=ir_plan if source == "nvda_ir" else (),
                        automatic=source in automatic,
                        recheck_revisions=args.recheck_revisions and source in automatic,
                    )
                    status = result.capture.parse_status if result.capture else "no_new_document"
                    print(f"{source}: {status}", flush=True)
                except (PermissionDenied, OfficialSourceError, ValueError, psycopg.Error):
                    print(f"{source}: not_due_or_unavailable", flush=True)
                    unavailable = True
            if not args.daemon:
                # Automatic one-shots must not report overall success if any
                # selected source could not be checked. Preserve legacy CLI.
                if automatic and unavailable:
                    raise SystemExit(1)
                return
            time.sleep(60)


if __name__ == "__main__":
    main()
