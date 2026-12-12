"""Opt-in daemon for official document capture (review required)."""

import argparse
import os
import time
from pathlib import Path

import httpx
import psycopg

from autoaxe.application.document_scheduler import parse_policy_plan, scan_once
from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.domain.canonical import strict_json
from autoaxe.domain.policy_decision_scope import NEW_SOURCES
from autoaxe.infrastructure.market_store import PermissionDenied


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-approved", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument(
        "--sources", nargs="+", choices=("boj", "sec_edgar", *NEW_SOURCES), required=True
    )
    parser.add_argument("--ciks", nargs="*", default=[])
    parser.add_argument("--policy-plan", type=Path)
    args = parser.parse_args()
    dsn = os.getenv("AUTOAXE_MARKET_RUNTIME_DSN")
    if not args.execute_approved or not dsn:
        parser.error("explicit opt-in and existing runtime DB required")
    if "sec_edgar" in args.sources and (not args.ciks or not os.getenv("AUTOAXE_SEC_CONTACT")):
        parser.error("SEC requires explicit CIKs and contact")
    requested = set(args.sources).intersection(NEW_SOURCES)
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
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=5) as client:
        while True:
            for source in sorted(set(args.sources)):
                try:
                    result = scan_once(
                        dsn,
                        client,
                        source,
                        ciks=tuple(args.ciks),
                        contact=os.environ.get("AUTOAXE_SEC_CONTACT", ""),
                        policy_plan=plan.get(source, ()),
                    )
                    status = result.capture.parse_status if result.capture else "no_new_document"
                    print(f"{source}: {status}", flush=True)
                except (PermissionDenied, OfficialSourceError, ValueError, psycopg.Error):
                    print(f"{source}: not_due_or_unavailable", flush=True)
            if not args.daemon:
                return
            time.sleep(60)


if __name__ == "__main__":
    main()
