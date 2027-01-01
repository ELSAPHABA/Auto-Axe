"""Only disposable tests opt into the synthetic 2027 NVDA calendar.

The parser-test evidence is not a real Nasdaq calendar review. The runtime
fixture leaves production seed dates and calendar/permission checks intact.
Use the supplied MonkeyPatch scope only for the actual-clock test segment;
the manifest review date is later than some historical virtual test clocks.
"""

import hashlib
import json
import os
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from test_equity_calendar_refresh import draft_file, fixture_row

from autoaxe.domain.equity_calendar import (
    ARCA_VERSION,
    CALENDAR_VERSION,
    ReviewedCalendar,
    load_calendar,
)
from autoaxe.domain.equity_price import VENUES, validate_candidate
from autoaxe.domain.equity_samples import history_candidates
from autoaxe.domain.market import Candidate
from autoaxe.domain.types import utc_string

_MANIFEST = "AUTOAXE_EQUITY_CALENDAR_MANIFEST"
_PIN = "AUTOAXE_EQUITY_CALENDAR_SHA256"
_YEAR_START = date(2027, 1, 1)
_NOW = datetime(2027, 1, 1, 15, tzinfo=UTC)
_REVIEWER = "synthetic-runtime-test-only"


def install_runtime_calendar_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ReviewedCalendar:
    """Install an explicitly pinned, finite synthetic manifest in this test scope."""
    path, digest = draft_file(tmp_path, [fixture_row(reviewer_ref=_REVIEWER)])
    monkeypatch.setenv(_MANIFEST, str(path))
    monkeypatch.setenv(_PIN, digest)
    return load_calendar(as_of=_YEAR_START)


def _legacy_rows():
    return [
        {
            "session_at": datetime(2026, 11, day, 15, tzinfo=UTC),
            "open": value,
            "high": value,
            "low": value,
            "close": value,
            "volume": "1000",
            "provider_final": True,
        }
        for day, value in ((24, "100"), (25, "102"))
    ]


def test_runtime_fixture_does_not_change_default_refusal_or_legacy_bar_basis(tmp_path, monkeypatch):
    monkeypatch.delenv(_MANIFEST, raising=False)
    monkeypatch.delenv(_PIN, raising=False)
    with pytest.raises(ValueError, match="unverified"):
        history_candidates("NVDA", _legacy_rows(), _NOW)

    with monkeypatch.context() as scoped:
        calendar = install_runtime_calendar_fixture(tmp_path, scoped)
        manifest = Path(os.environ[_MANIFEST])
        raw = manifest.read_bytes()
        assert manifest.parent == tmp_path
        assert hashlib.sha256(raw).hexdigest() == os.environ[_PIN]
        assert json.loads(raw)["years"] == [fixture_row(reviewer_ref=_REVIEWER)]

        # January 1 is a reviewed holiday within this synthetic fixture; old
        # completed bars are still admitted at the 2027 capture clock.
        assert calendar.close("NVDA", _YEAR_START, as_of=_YEAR_START) is None
        version = calendar.year("NVDA", _YEAR_START, as_of=_YEAR_START).version
        assert version.startswith("reviewed_NVDA_2027_")
        assert calendar.year("QLD", _YEAR_START, as_of=_YEAR_START).version == ARCA_VERSION
        assert calendar.close("NVDA", date(2027, 1, 4)) == datetime(2027, 1, 4, 21, tzinfo=UTC)
        rows = history_candidates("NVDA", _legacy_rows(), _NOW)
        assert [row.key for row in rows] == ["2026-11-24", "2026-11-25"]
        assert [row.value for row in rows] == ["100", "102"]
        assert all(row.metadata["calendar_version"] == CALENDAR_VERSION for row in rows)
        assert all(row.metadata["historical_backfill_valid"] is False for row in rows)
        assert all(row.available_at == row.received_at == _NOW for row in rows)
        assert all(row.source_event_at is None for row in rows)

    assert _MANIFEST not in os.environ and _PIN not in os.environ
    with pytest.raises(ValueError, match="unverified"):
        history_candidates("NVDA", _legacy_rows(), _NOW)


@pytest.mark.parametrize("symbol", ("NVDA", "QLD"))
def test_runtime_fixture_current_quote_requires_symbol_specific_calendar_pin(
    tmp_path, monkeypatch, symbol
):
    calendar = install_runtime_calendar_fixture(tmp_path, monkeypatch)
    at = datetime(2027, 1, 4, 16, tzinfo=UTC)
    day = at.date()
    version = calendar.year(symbol, day, as_of=day).version
    assert version != CALENDAR_VERSION
    candidate = Candidate(
        f"{symbol}_REGULAR_PRICE",
        utc_string(at),
        "100",
        at,
        at,
        at,
        metadata={
            "venue": VENUES[symbol],
            "currency": "USD",
            "price_basis": "unadjusted",
            "session_date": day.isoformat(),
            "calendar_version": version,
            "source_time_verified": True,
            "regular_session_verified": True,
            "halted": False,
            "invalidated": False,
            "provider_evidence": _REVIEWER,
        },
    )
    validate_candidate(candidate, symbol)
    with pytest.raises(ValueError, match="unverified regular price contract"):
        validate_candidate(
            replace(
                candidate, metadata={**candidate.metadata, "calendar_version": CALENDAR_VERSION}
            ),
            symbol,
        )


def test_runtime_fixture_is_time_bounded_and_restores_existing_environment(tmp_path, monkeypatch):
    monkeypatch.setenv(_MANIFEST, "prior-test-manifest")
    monkeypatch.setenv(_PIN, "prior-test-pin")
    with monkeypatch.context() as scoped:
        calendar = install_runtime_calendar_fixture(tmp_path, scoped)
        # Existing historical replay uses 2026-11-25; this synthetic operator
        # review must never be implicitly backdated to that replay.
        with pytest.raises(ValueError, match="future calendar review"):
            load_calendar(as_of=date(2026, 11, 25))
        with pytest.raises(ValueError, match="unverified"):
            history_candidates("NVDA", _legacy_rows(), datetime(2028, 1, 4, 15, tzinfo=UTC))
        assert calendar.year("QLD", date(2028, 1, 4)).version == ARCA_VERSION
        path = Path(os.environ[_MANIFEST])
        path.write_bytes(path.read_bytes() + b" ")
        with pytest.raises(ValueError, match="hash"):
            load_calendar(as_of=_YEAR_START)
    assert os.environ[_MANIFEST] == "prior-test-manifest"
    assert os.environ[_PIN] == "prior-test-pin"
