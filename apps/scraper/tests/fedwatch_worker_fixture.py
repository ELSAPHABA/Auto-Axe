"""Test-only entrypoint: actual worker to a local ephemeral mTLS broker."""

import argparse
import csv
import io
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from autoaxe_scraper import fedwatch_archive as archive
from autoaxe_scraper.worker import TLSBroker, run_once


def archive_fixture(patch, broker):
    today = datetime.now(UTC).date()
    history = io.StringIO()
    writer = csv.writer(history)
    writer.writerow(archive.HEADER)
    meetings = []
    for index in range(8):
        meeting = today + timedelta(days=10 + 42 * index)
        bands = [("375-400 (Current)", 93 - index), ("400-425", 7 + index)]
        for band, p in bands:
            writer.writerow([today, meeting, band, p, "", "", "", "", "", "", ""])
        meetings.append(
            {
                "meeting_date": meeting.isoformat(),
                "rate_probabilities": [{"range": band, "now": p} for band, p in bands],
            }
        )
    daily = json.dumps(
        {
            "snapshot_date": today.isoformat(),
            "source_url": archive.ORIGIN,
            "num_meetings": len(meetings),
            "meetings": meetings,
        }
    ).encode()
    calls = []

    def download(name, *, permit):
        permit()
        calls.append(name)
        if name == archive.HISTORY:
            raw = history.getvalue().encode()
        else:
            assert name == f"daily/{today}.json"
            raw = daily
        permit()
        return raw

    patch.setattr(archive, "download", download)
    patch.setenv("AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED", "1")
    assert run_once(broker, archive.SOURCE) == "quarantined"
    assert calls == [archive.HISTORY, f"daily/{today}.json"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("ok", "rate_limit", "archive"))
    parser.add_argument("port", type=int)
    parser.add_argument("cert_dir", type=Path)
    parser.add_argument("permission_version", type=int)
    parser.add_argument("--compose-fixture", action="store_true")
    args = parser.parse_args()
    # Only the isolated Compose smoke uses the service DNS name. Never accept
    # arbitrary external broker URLs, provider endpoints or manifests.
    if args.compose_fixture and os.getenv("AUTOAXE_TEST_LOOPBACK_HTTP") != "1":
        parser.error("explicit offline Compose fixture required")
    broker = TLSBroker(
        "scrape-broker" if args.compose_fixture else "127.0.0.1",
        args.port,
        str(args.cert_dir / ("server-ca.pem" if args.compose_fixture else "ca.pem")),
        str(args.cert_dir / "worker.pem"),
        str(args.cert_dir / "worker.key"),
    )
    with TemporaryDirectory(prefix="fedwatch-worker-fixture-") as tmp:
        with pytest.MonkeyPatch.context() as patch:
            if args.mode == "archive":
                archive_fixture(patch, broker)
            else:
                from test_fedwatch_native import exercise_v6_fixture

                exercise_v6_fixture(
                    patch,
                    Path(tmp),
                    args.mode,
                    capture=lambda c: run_once(broker, "cme_fedwatch", contract=c),
                    permission_version=args.permission_version,
                )
    print("offline FedWatch worker fixture passed")


if __name__ == "__main__":
    main()
