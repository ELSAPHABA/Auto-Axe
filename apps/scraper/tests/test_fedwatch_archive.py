import csv
import io
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from autoaxe_scraper import fedwatch_archive as archive
from autoaxe_scraper import worker
from autoaxe_scraper.parsers import SchemaChanged
from autoaxe_scraper.transport import ProviderHTTPError


def test_archive_scrapling_path_only_with_verified_egress(monkeypatch):
    from autoaxe_scraper import scrapling_chain

    monkeypatch.setenv("AUTOAXE_FEDWATCH_ARCHIVE_SCRAPLING_EGRESS_VERIFIED", "1")
    monkeypatch.setenv("AUTOAXE_FEDWATCH_ARCHIVE_BROWSER_EGRESS_VERIFIED", "1")
    calls = []

    def fetch(url, *, permit, browser_egress_verified):
        assert browser_egress_verified is True
        assert url == f"https://{archive.HOST}{archive.ROOT}{archive.HISTORY}"
        permit()
        calls.append("fetch")
        return b"fixture"

    monkeypatch.setattr(scrapling_chain, "fetch_reviewed_archive", fetch)
    assert archive.download(archive.HISTORY, permit=lambda: calls.append("permit")) == (b"fixture")
    assert calls == ["permit", "fetch"]


def fixtures():
    today = datetime.now(UTC).date()
    meeting = today + timedelta(days=10)
    bands = [("350-375", 45), ("375-400 (Current)", 48), ("400-425", 7)]
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(archive.HEADER)
    writer.writerow(
        [today - timedelta(days=1), "invalid-old", "old", 0, "", "", "", "", "", "", ""]
    )
    for band, p in bands:
        writer.writerow([today, meeting, band, p, "", "", "", "", "", "", "375-4001"])
    daily = {
        "snapshot_date": today.isoformat(),
        "source_url": archive.ORIGIN,
        "num_meetings": 1,
        "meetings": [
            {
                "meeting_date": meeting.isoformat(),
                "current_target": "375-4001",
                "rate_probabilities": [{"range": band, "now": p} for band, p in bands],
            }
        ],
    }
    return today, stream.getvalue().encode(), daily


def test_archive_formats_and_provenance():
    today, history, daily = fixtures()
    a = archive.parse_history(history, today=today)
    b = archive.parse_daily(json.dumps(daily).encode(), snapshot=today, today=today)
    assert archive.equivalent(a, b)
    assert a["value"] == b["value"] == "7"
    assert b["series_id"] == archive.SID
    assert b["source_event_at"] is None
    assert b["automated_trading_allowed"] is False
    assert b["details"]["snapshot_date"] == today.isoformat()
    assert b["details"]["current_lower_bp"] == 375


def test_csv_accepts_independent_one_decimal_rounding():
    today, _, _ = fixtures()
    meeting = today + timedelta(days=10)
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(archive.HEADER)
    for band, probability in (
        ("375-400 (Current)", "0.0"),
        ("400-425", "91.3"),
        ("425-450", "8.8"),
    ):
        writer.writerow([today, meeting, band, probability, "", "", "", "", "", "", ""])
    result = archive.parse_history(stream.getvalue().encode(), today=today)
    assert result["value"] == "100.1"
    assert result["details"]["archive_format"] == "csv"


def comparison_fixtures():
    """Upstream-shaped synthetic CSV / daily JSON with all four published columns."""
    today, _, daily = fixtures()
    outcomes = daily["meetings"][0]["rate_probabilities"]
    for outcome, now, d1, w1, m1, is_top in zip(
        outcomes,
        ("0.0", "73.5", "26.5"),
        ("0.0", "72.5", "27.5"),
        ("2.0", "70.0", "28.0"),
        ("15.0", "60.0", "25.0"),
        ("0", "1", "0"),
        strict=True,
    ):
        outcome.update(now=now, day1=d1, week1=w1, month1=m1, is_most_likely=is_top)
    daily["meetings"][0]["summary"] = {"ease": 0, "no_change": 73.5, "hike": 26.5}
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=archive.HEADER)
    writer.writeheader()
    for outcome in outcomes:
        writer.writerow(
            {
                "snapshot_date": today,
                "meeting_date": daily["meetings"][0]["meeting_date"],
                "rate_range": outcome["range"],
                "prob_now": outcome["now"],
                "prob_1d": outcome["day1"],
                "prob_1w": outcome["week1"],
                "prob_1m": outcome["month1"],
                "is_most_likely": outcome["is_most_likely"],
                "contract": "ZQZ6",
                "mid_price": "95.9125",
                "current_target_rate": "375-40037",  # Upstream may concatenate a counter.
            }
        )
    return today, stream.getvalue().encode(), daily


def test_published_comparison_distributions_validated_without_changing_provenance():
    today, history, daily = comparison_fixtures()
    a = archive.parse_history(history, today=today)
    b = archive.parse_daily(json.dumps(daily).encode(), snapshot=today, today=today)
    assert archive.equivalent(a, b)
    assert a["value"] == "26.5"
    # The archive's noncanonical `current_target_rate` is never used to
    # determine the target; the visible (Current) label is authoritative.
    assert a["details"]["current_lower_bp"] == 375
    assert "prob_1d" not in a["details"]["meetings"][0]


def test_upstream_all_zero_historical_comparison_means_unavailable():
    today, history, daily = comparison_fixtures()
    for outcome in daily["meetings"][0]["rate_probabilities"]:
        outcome["month1"] = "0"
    rows = list(csv.DictReader(io.StringIO(history.decode())))
    for row in rows:
        row["prob_1m"] = "0"
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=archive.HEADER)
    writer.writeheader()
    writer.writerows(rows)
    parsed_csv = archive.parse_history(stream.getvalue().encode(), today=today)
    parsed_json = archive.parse_daily(json.dumps(daily).encode(), snapshot=today, today=today)
    assert archive.equivalent(parsed_csv, parsed_json)
    assert parsed_csv["value"] == "26.5"


@pytest.mark.parametrize("broken", ["partial", "sum", "top", "duplicate", "metadata"])
def test_csv_rejects_incomplete_or_inconsistent_upstream_comparisons(broken):
    today, history, _ = comparison_fixtures()
    rows = list(csv.DictReader(io.StringIO(history.decode())))
    if broken == "partial":
        rows[1]["prob_1w"] = ""
    elif broken == "sum":
        rows[1]["prob_1w"] = "55.0"
    elif broken == "top":
        rows[2]["is_most_likely"] = "1"
    elif broken == "duplicate":
        rows.append(dict(rows[0]))
    else:
        rows[0]["contract"] = "OTHER"
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=archive.HEADER)
    writer.writeheader()
    writer.writerows(rows)
    with pytest.raises(SchemaChanged):
        archive.parse_history(stream.getvalue().encode(), today=today)


@pytest.mark.parametrize("broken", ["partial", "sum", "summary"])
def test_json_rejects_invalid_upstream_comparison_columns(broken):
    today, _, daily = comparison_fixtures()
    if broken == "partial":
        del daily["meetings"][0]["rate_probabilities"][0]["week1"]
    elif broken == "sum":
        daily["meetings"][0]["rate_probabilities"][1]["month1"] = "6.0"
    else:
        daily["meetings"][0]["summary"]["hike"] = 90
    with pytest.raises(SchemaChanged):
        archive.parse_daily(json.dumps(daily).encode(), snapshot=today, today=today)


def test_csv_rejects_large_distribution_overflow():
    today, _, _ = fixtures()
    meeting = today + timedelta(days=10)
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(archive.HEADER)
    for band, probability in (
        ("375-400 (Current)", "0.0"),
        ("400-425", "91.3"),
        ("425-450", "9.8"),
    ):
        writer.writerow([today, meeting, band, probability, "", "", "", "", "", "", ""])
    with pytest.raises(SchemaChanged, match="total mismatch"):
        archive.parse_history(stream.getvalue().encode(), today=today)


@pytest.mark.parametrize("mode", ["total", "marker", "duplicate", "future", "stale", "origin"])
def test_reject_invalid_archive(mode):
    today, _, daily = fixtures()
    outcomes = daily["meetings"][0]["rate_probabilities"]
    snapshot = today
    if mode == "total":
        outcomes[0]["now"] = 99
    elif mode == "marker":
        outcomes[1]["range"] = "375-400"
    elif mode == "duplicate":
        outcomes.append(outcomes[0])
    elif mode == "future":
        snapshot += timedelta(days=1)
    elif mode == "stale":
        snapshot -= timedelta(days=8)
    else:
        daily["source_url"] = "https://example.test/"
    daily["snapshot_date"] = snapshot.isoformat()
    with pytest.raises(SchemaChanged):
        archive.parse_daily(json.dumps(daily).encode(), snapshot=snapshot, today=today)


@pytest.mark.parametrize("mode", ["both", "csv_only", "json_only", "conflict", "denied"])
def test_download_selection(monkeypatch, mode):
    today, history, daily = fixtures()
    if mode == "conflict":
        daily["meetings"][0]["rate_probabilities"][0]["now"] = 44
        daily["meetings"][0]["rate_probabilities"][2]["now"] = 8
    data = json.dumps(daily).encode()
    calls = []

    def download(name, *, permit):
        calls.append(name)
        if mode == "denied":
            raise ProviderHTTPError(429, "3600")
        if name == archive.HISTORY:
            if mode == "json_only":
                raise ProviderHTTPError(404, None)
            return history
        assert name == f"daily/{today}.json"
        if mode == "csv_only":
            raise ProviderHTTPError(404, None)
        return data

    monkeypatch.setenv("AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED", "1")
    monkeypatch.setattr(archive, "download", download)
    if mode == "denied":
        with pytest.raises(ProviderHTTPError):
            archive.fetch_archive(permit=MagicMock())
        assert calls == [archive.HISTORY]
    else:
        result = archive.fetch_archive(permit=MagicMock())
        assert result["details"]["archive_format"] == ("json" if mode == "json_only" else "csv")
        assert calls == (
            [archive.HISTORY, f"daily/{today}.json"] if mode == "json_only" else [archive.HISTORY]
        )


def test_archive_egress_before_claim(monkeypatch):
    monkeypatch.delenv("AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED", raising=False)
    broker = MagicMock()
    with pytest.raises(worker.BrokerError, match="egress"):
        worker.run_once(broker, archive.SOURCE)
    broker.post.assert_not_called()


@pytest.mark.parametrize("revoked", [False, True])
def test_archive_worker_claim_fetch_and_quarantine(monkeypatch, revoked):
    today, history, daily = fixtures()
    broker = MagicMock()
    job = {
        "job_id": str(uuid4()),
        "source_id": archive.SOURCE,
        "adapter_version": 1,
        "schema_version": 1,
        "params": {},
        "job_nonce": "n" * 43,
        "lease_token": "t" * 43,
        "deadline_at": (datetime.now(UTC) + timedelta(seconds=60)).isoformat(),
        "lease_expires_at": (datetime.now(UTC) + timedelta(seconds=30)).isoformat(),
        "permission_version": 1,
    }
    requests = []

    def post(path, payload):
        if path.endswith("/claim"):
            assert payload["source_id"] == archive.SOURCE
            return job
        if path.endswith("/heartbeat"):
            return {"status": "revoked" if revoked else "leased"}
        assert path.endswith("/result")
        assert payload["source_id"] == archive.SOURCE
        assert payload["candidates"] == [archive.parse_history(history, today=today)]
        return {"status": "quarantined"}

    def download(name, *, permit):
        permit()
        requests.append(name)
        raw = history if name == archive.HISTORY else json.dumps(daily).encode()
        permit()
        return raw

    broker.post.side_effect = post
    monkeypatch.setenv("AUTOAXE_FEDWATCH_ARCHIVE_EGRESS_VERIFIED", "1")
    monkeypatch.setattr(archive, "download", download)
    if revoked:
        with pytest.raises(worker.BrokerError, match="lease"):
            worker.run_once(broker, archive.SOURCE)
        assert requests == []
        assert not any(call.args[0].endswith("/result") for call in broker.post.call_args_list)
    else:
        assert worker.run_once(broker, archive.SOURCE) == "quarantined"
        assert requests == [archive.HISTORY]
