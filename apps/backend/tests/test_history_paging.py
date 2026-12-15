"""Clock-independent unit checks for authorized history page contracts."""

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from autoaxe.adapters.authorized_market_api import displayed_quality
from autoaxe.domain.catalog import catalog
from autoaxe.domain.history_paging import HistoryCursor, HistoryFilter, history_time_basis
from autoaxe.domain.market import Quality
from autoaxe.infrastructure.authorized_market import HistoryWindow

NOW = datetime(2024, 12, 15, 10, 0, 0, 123456, tzinfo=UTC)
OID = UUID("00000000-0000-0000-0000-000000000001")


def scope(filters, **overrides):
    return filters.scope(
        catalog()["VIX"],
        **{
            "cutoff": NOW,
            "version": 100,
            "permission_version": 1,
            "private_use": True,
            **overrides,
        },
    )


def test_cursor_preserves_microseconds_and_full_bigint_without_js_rounding():
    original = HistoryCursor(scope(HistoryFilter(20)), NOW, 2**63 - 1, 2**63 - 2, OID)
    assert HistoryCursor.decode(original.encode()) == original


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "!" * 2049,
        "not-base64!",
        base64.urlsafe_b64encode(b"{}").decode(),
        *[
            base64.urlsafe_b64encode(json.dumps(data).encode()).decode()
            for data in [
                ["a" * 64, "2024-01-01T00:00:00", 5, 1, str(OID)],
                ["a" * 64, NOW.isoformat(), True, 1, str(OID)],
                ["a" * 64, NOW.isoformat(), 5, 6, str(OID)],
                ["a" * 64, NOW.isoformat(), 2**63, 1, str(OID)],
                ["a" * 64, NOW.isoformat(), 5, 0, str(OID)],
                ["a" * 64, NOW.isoformat(), 5, 1, "not-a-uuid"],
                ["z" * 64, NOW.isoformat(), 5, 1, str(OID)],
            ]
        ],
    ],
)
def test_malformed_cursor_is_rejected(bad):
    with pytest.raises(ValueError, match="invalid history cursor"):
        HistoryCursor.decode(bad)


def test_scope_changes_with_every_query_or_authority_parameter():
    baseline = HistoryFilter(20, range_days=30, quality=Quality.VALID)
    expected = scope(baseline)
    for altered in (
        replace(baseline, limit=21),
        replace(baseline, range_days=31),
        replace(baseline, quality=Quality.STALE),
        HistoryFilter(20, start=NOW - timedelta(days=30), end=NOW),
    ):
        assert scope(altered) != expected
    for overrides in (
        {"cutoff": NOW + timedelta(microseconds=1)},
        {"version": 101},
        {"permission_version": 2},
        {"private_use": False},
    ):
        assert scope(baseline, **overrides) != expected


def test_history_bounds_and_basis():
    assert HistoryFilter(1, range_days=30).bounds(NOW) == (NOW - timedelta(days=30), NOW)
    assert HistoryFilter(1, start=NOW).bounds(NOW) == (NOW, None)
    assert HistoryFilter(1, end=NOW).bounds(NOW) == (None, NOW)
    assert HistoryFilter(1).bounds(NOW) == (None, None)
    with pytest.raises(ValueError):
        HistoryFilter(1, end=NOW + timedelta(microseconds=1)).bounds(NOW)
    with pytest.raises(ValueError):
        HistoryFilter(1, range_days=1, start=NOW)
    with pytest.raises(ValueError):
        HistoryFilter(1, start=NOW, end=NOW)
    with pytest.raises(ValueError):
        HistoryFilter(1, range_days=3650).bounds(datetime(1, 1, 1, tzinfo=UTC))
    assert history_time_basis("NVDA_DAILY_OHLCV") == "session_date"
    assert history_time_basis("US_STOCK_DAILY_CUM_VOLUME_1S_NVDA") == "received_at"
    assert history_time_basis("VIX") == "source_event_at"


def test_lookahead_continuation_uses_last_consumed_candidate_not_match():
    rows = [
        {"series_version": version, "observation_id": UUID(int=version)} for version in (7, 6, 5)
    ]
    window = HistoryWindow(rows, NOW, 7, "a" * 64, None, None, "source_event_at")
    token = window.continuation(2)
    assert token is not None
    cursor = HistoryCursor.decode(token)
    assert (cursor.anchor_version, cursor.anchor_id) == (6, UUID(int=6))
    assert window.continuation(3) is None
    with pytest.raises(ValueError):
        window.continuation(0)
    assert replace(window, rows=[]).continuation(0) is None


@pytest.mark.parametrize(
    ("series", "stored", "age", "expected"),
    [
        ("VIX_YAHOO_WS", "unknown", 10, "unknown"),
        ("VIX_YAHOO_WS", "unknown", 10.000001, "stale"),
        ("WTI_YAHOO_FUTURES_HISTORY", "unknown", 11, "stale"),
        ("UST_5Y", "valid", 300, "unknown"),
        ("UST_5Y", "valid", 300.000001, "stale"),
        ("NASDAQ100_CME_NQ_YAHOO_DELAYED", "unknown", None, "unknown"),
        ("VIX", "valid", 9999, "valid"),
        ("UST_5Y", "no_data", 9999, "no_data"),
    ],
)
def test_exact_display_quality_filter_keeps_existing_semantics(series, stored, age, expected):
    row = {
        "quality": stored,
        "source_event_at": NOW - timedelta(seconds=age) if age is not None else None,
    }
    assert displayed_quality(series, row, NOW) == expected
