"""Opt-in DB-only capture worker. No network transport or provider credential."""

import argparse
import os
import time
from uuid import uuid4

import psycopg

from autoaxe.application import workflow_refresh as refresh
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.entrypoints.market_poll_cli import SCOPES
from autoaxe.infrastructure import workflow_capture as capture
from autoaxe.infrastructure import workflow_committed_sequence as sequence
from autoaxe.infrastructure import workflow_market as market
from autoaxe.infrastructure.market_store import PermissionDenied


def run_once(
    app_dsn: str,
    dry_dsn: str,
    market_dsn: str,
    worker: str,
    *,
    dispatch_dsn: str | None = None,
    poll_scope: str | None = None,
) -> str:
    if (dispatch_dsn is None) != (poll_scope is None) or (
        poll_scope is not None and poll_scope not in SCOPES
    ):
        raise ValueError("explicit registered poll scope and runtime DSN required")
    with psycopg.connect(dry_dsn, connect_timeout=3) as mode:
        mode.execute("SET LOCAL statement_timeout='5s'")
        lease = capture.claim(mode, worker, seconds=20 if dispatch_dsn else 10)
    if lease is None:
        return "idle"
    try:
        with psycopg.connect(app_dsn, connect_timeout=3) as app:
            app.execute("SET LOCAL statement_timeout='5s'")
            allowed = capture.check_authority(app, lease)
        payload = None
        if allowed:
            with psycopg.connect(dry_dsn, connect_timeout=3) as mode:
                mode.execute("SET LOCAL statement_timeout='5s'")
                payload = capture.prepare(mode, lease)
        preview = None
        if payload is not None:
            try:
                with psycopg.connect(market_dsn, connect_timeout=3) as conn:
                    preview = market.preview(conn, payload, lease.run_id)
            except (psycopg.Error, ValueError, PermissionError):
                pass
        # No database transaction spans the read of the market ledger.
        # Recheck the principal and hold the grant lock while committing the
        # reference-only receipt. Source grants are historical at snapshot time.
        with psycopg.connect(app_dsn, connect_timeout=3) as app:
            app.execute("SET LOCAL statement_timeout='5s'")
            allowed = allowed and capture.check_authority(app, lease)
            with psycopg.connect(dry_dsn, connect_timeout=3) as mode:
                mode.execute("SET LOCAL statement_timeout='5s'")
                mode.execute("SET LOCAL transaction_timeout='15s'")
                targets = capture.automatic_targets(mode, lease.run_id, lease.request_id)
                if lease.request_id.startswith(capture.AUTO_PREFIX) and not targets:
                    raise capture.LeaseLost("automatic capture generation missing")
                configured = dispatch_dsn is not None and (
                    not targets or bool(poll_scope and targets <= frozenset(SCOPES[poll_scope]))
                )
                auto_ok = False
                if (
                    allowed
                    and lease.refresh_requested
                    and preview is not None
                    and (not preview.complete or bool(targets))
                    and not preview.unsupported
                    and dispatch_dsn
                    and poll_scope
                    and configured
                    and capture.prepare(mode, lease) is not None
                    and not any(p.status == "denied" for p in preview.points)
                ):
                    scope = frozenset(SCOPES[poll_scope])
                    if targets:
                        scope &= targets
                    existing = {
                        r.series_id: r
                        for r in capture.dispatches(
                            mode,
                            lease.run_id,
                            lease.request_id,
                        )
                    }
                    additions = []
                    # Short, bounded DB-only admission. The committed market
                    # receipt makes a crash before mode commit recoverable.
                    with psycopg.connect(dispatch_dsn, connect_timeout=3) as market_conn:
                        market_conn.execute("SET LOCAL statement_timeout='3s'")
                        market_conn.execute("SET LOCAL transaction_timeout='5s'")
                        for point in preview.points:
                            if point.series_id in existing or not refresh.eligible(
                                point,
                                scope,
                                refresh_ready=bool(targets),
                            ):
                                continue
                            if capture.prepare(mode, lease) is None:
                                raise capture.LeaseLost("capture deadline reached")
                            key = canonical_sha256(
                                [
                                    "workflow-refresh-v1",
                                    lease.run_id,
                                    lease.request_id,
                                    lease.digest,
                                    point.series_id,
                                ]
                            )
                            try:
                                ref = refresh.admit(
                                    market_conn, point, scope, key, refresh_ready=bool(targets)
                                )
                            except PermissionDenied:
                                # Never reissue a cross-DB admission under changed authority.
                                continue
                            additions.append(ref)
                            existing[point.series_id] = ref
                        pending = any(
                            r.series_id in scope and refresh.waiting(market_conn, r, preview.as_of)
                            for r in existing.values()
                        )
                        auto_ok = (
                            bool(targets)
                            and targets <= existing.keys()
                            and preview.complete
                            and all(
                                p.status == "ready"
                                and p.permission_version == existing[p.series_id].permission_version
                                and p.mapping_version == existing[p.series_id].mapping_version
                                for p in preview.points
                                if p.series_id in targets
                            )
                            and all(
                                refresh.completed(market_conn, existing[sid], preview.as_of)
                                for sid in targets
                            )
                        )
                    for ref in additions:
                        capture.record_dispatch(mode, lease, ref)
                    if pending:
                        capture.defer(mode, lease)
                        return "waiting"
                saved = capture.finish(
                    mode,
                    lease,
                    authorized=allowed,
                    preview=preview,
                    dispatch_configured=configured,
                )
                if targets and saved.status == "captured":
                    with psycopg.connect(market_dsn, connect_timeout=3) as conn:
                        sequence.apply_followup(mode, conn, lease, refresh_ok=auto_ok)
                return saved.status
    except capture.LeaseLost:
        return "lease_lost"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, choices=range(1, 61), default=2)
    parser.add_argument("--poll-scope", choices=sorted(SCOPES))
    parser.add_argument("--dispatch-approved", action="store_true")
    args = parser.parse_args()
    app = os.getenv("AUTOAXE_APP_RUNTIME_DSN")
    dry = os.getenv("AUTOAXE_DRY_RUN_RUNTIME_DSN")
    market_dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
    if not app or not dry or not market_dsn:
        parser.error("app, dry-run and market read DSNs are required")
    if bool(args.poll_scope) != args.dispatch_approved:
        parser.error("poll scope and explicit dispatch approval must be supplied together")
    dispatch_dsn = os.getenv("AUTOAXE_MARKET_RUNTIME_DSN") if args.dispatch_approved else None
    if args.dispatch_approved and not dispatch_dsn:
        parser.error("existing market runtime DSN required for approved dispatch")
    worker = "capture-" + uuid4().hex
    while True:
        try:
            result = run_once(
                app, dry, market_dsn, worker, dispatch_dsn=dispatch_dsn, poll_scope=args.poll_scope
            )
        except (psycopg.Error, ValueError, KeyError, PermissionError):
            print("capture worker: store or authority unavailable", flush=True)
            if args.once:
                raise SystemExit(1) from None
        else:
            if args.once or result != "idle":
                print("capture worker: " + result, flush=True)
            if args.once:
                return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
