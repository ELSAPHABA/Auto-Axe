"""Child process for disposable recovery tests; never contact a provider."""

import json
import os
import sys
from datetime import datetime
from unittest.mock import patch

import psycopg

from autoaxe.application import market_worker, pizzint_poll, scrape_broker
from autoaxe.application.collection import FetchError
from autoaxe.application.polling import record_failure, tick
from autoaxe.domain.market import Candidate
from autoaxe.infrastructure import collection_provenance, jobs
from autoaxe.infrastructure.market_store import verify_connection

SID = "BINANCE_GLOBAL_ACCOUNTS_BTCUSDT"
OWNER = "poll:binance_futures"


def pause(**details):
    print(json.dumps({"stage": "held", **details}), flush=True)
    if sys.stdin.readline().strip() != "continue":
        raise RuntimeError("fixture interrupted")


def main():
    assert os.getenv("AUTOAXE_DISPOSABLE_DB") == "true"
    args = json.loads(sys.stdin.readline())
    dsn, mode = args["dsn"], args["mode"]
    with psycopg.connect(dsn) as conn:
        verify_connection(conn, write=True)
        assert conn.execute("SELECT current_database()").fetchone() == ("autoaxe_market",)
    stamp = datetime.fromisoformat(args["stamp"])
    value = args.get("value", "1.25")
    candidate = Candidate(SID, args.get("key", "recovery-1"), value, stamp, stamp, stamp)

    def collect(sid):
        assert sid == SID
        if mode == "stale-error":
            pause()
            raise FetchError(args.get("status", 403), "900")
        if mode == "429":
            raise FetchError(429, "900")
        if mode == "forbid":
            raise AssertionError("unexpected transport")
        return [candidate, candidate]

    if mode in {"hold-write", "hold-db"}:
        original = collection_provenance.record

        def hold_record(conn, *args, **kwargs):
            proof = original(conn, *args, **kwargs)
            pause(pid=conn.info.backend_pid, job=proof.job_id)
            return proof

        # Short real lease for this test only. All actual claim/finish/ingest
        # and transaction behavior remains the production code.
        def short_claim(conn, **kwargs):
            return jobs.claim(conn, lease_seconds=10, **kwargs)

        with (
            patch.object(market_worker, "claim", short_claim),
            patch.object(collection_provenance, "record", hold_record),
        ):
            try:
                result = tick(dsn, [SID], collect)
            except psycopg.OperationalError:
                if mode != "hold-db":
                    raise
                result = "db_disconnected"
    elif mode.startswith("pizza"):

        def fetch(permit):
            if mode == "pizza-forbid":
                raise AssertionError("unexpected PizzINT request")
            permit()
            if mode == "pizza-hold":
                pause()
            return {
                "series_id": pizzint_poll.SERIES,
                "value": "3",
                "source_event_at": stamp.isoformat(),
                "quality": "manual_review_required",
                "automated_trading_allowed": False,
            }

        result = pizzint_poll.poll_once(dsn, fetch)
    elif mode.startswith("scrape"):
        with psycopg.connect(dsn) as conn:
            lease = scrape_broker.claim(
                conn,
                source="toss",
                scheduled_only=True,
                lease_seconds=2 if mode == "scrape-hold" else 30,
            )
        assert lease is not None
        details = {"job": lease.job_id, "token": lease.lease_token, "nonce": lease.nonce}
        if mode == "scrape-hold":
            pause(**details)
        with psycopg.connect(dsn) as conn:
            result = scrape_broker.complete(
                conn,
                lease.job_id,
                "toss",
                lease.lease_token,
                lease.nonce,
                [
                    {
                        "series_id": "UST_2Y_TOSS",
                        "value": "4.2",
                        "source_event_at": None,
                        "quality": "manual_review_required",
                        "automated_trading_allowed": False,
                    }
                ],
            )
        # Response loss after the database committed the quarantine.
        pause(**details)
    elif mode == "stale-error" or mode == "direct":
        result = market_worker.run_one(
            dsn, collect, owner=OWNER, series=[SID], on_failure=record_failure
        )
    else:
        result = tick(dsn, [SID], collect)
    print(json.dumps({"stage": "done", "result": result}), flush=True)


if __name__ == "__main__":
    main()
