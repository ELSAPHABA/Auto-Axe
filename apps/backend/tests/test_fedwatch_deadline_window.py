"""CME rendering deadline must match the bounded headless browser worker."""

from datetime import UTC, datetime, timedelta

import pytest

from autoaxe.application.scrape_broker import scrape_deadline_window
from autoaxe.domain.fedwatch import direct_capture


def test_fedwatch_15_minute_job_deadline_only_applies_to_direct_cme():
    assert scrape_deadline_window("cme_fedwatch") == timedelta(minutes=15)
    for source in ("cnn", "toss", "dramexchange", "cme_fedwatch_archive"):
        assert scrape_deadline_window(source) == timedelta(minutes=5)


def test_direct_capture_is_worker_evidence_not_receipt_or_source_event():
    received = datetime(2026, 12, 8, 1, tzinfo=UTC)
    captured = received - timedelta(hours=2)
    original = {"captured_at": captured.isoformat(), "meetings": []}
    assert direct_capture(original, received) == (captured, {"meetings": []})
    assert original["captured_at"] == captured.isoformat()
    assert direct_capture({"meetings": []}, received) == (None, {"meetings": []})
    for invalid in (
        (received + timedelta(seconds=1)).isoformat(),
        (received - timedelta(hours=24, seconds=1)).isoformat(),
        "2026-12-08T01:00:00",
        "2026-12-08T01:00:00+09:00",
        None,
    ):
        with pytest.raises(ValueError):
            direct_capture({"captured_at": invalid}, received)
