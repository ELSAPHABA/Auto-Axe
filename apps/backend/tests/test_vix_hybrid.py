"""Offline calendar and Chart normalization regression cases."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from autoaxe.adapters.vix_http import SID, HistoryNotReady, normalize_chart
from autoaxe.domain.market import Quality
from autoaxe.domain.vix_calendar import NY, close_at, last_completed_day, market_state

KST = ZoneInfo("Asia/Seoul")


@pytest.mark.parametrize(
    "kst,expected",
    [
        ("2026-12-06T12:00:00", "closed"),
        ("2026-12-07T10:14:59", "closed"),
        ("2026-12-07T10:15:00", "preopen"),
        ("2026-12-07T17:14:59", "preopen"),
        ("2026-12-07T17:15:00", "open"),
        ("2026-12-07T23:25:00", "preopen"),
        ("2026-12-07T23:31:00", "open"),
        ("2026-12-08T06:15:00", "closed"),
        ("2026-07-06T09:14:59", "closed"),
        ("2026-07-06T09:15:00", "preopen"),
        ("2026-07-06T16:15:00", "open"),
        ("2026-11-26T10:15:00", "closed"),
        ("2026-11-27T10:15:00", "preopen"),
        ("2026-11-28T03:00:00", "closed"),
        ("2026-12-25T10:15:00", "closed"),
        ("2027-01-04T10:15:00", "preopen"),
    ],
)
def test_calendar(kst, expected):
    assert market_state(datetime.fromisoformat(kst).replace(tzinfo=KST)) == expected


def test_completed_session_and_unreviewed():
    now = datetime(2026, 12, 6, 0, tzinfo=KST)
    assert last_completed_day(now) == date(2026, 12, 4)
    assert last_completed_day(datetime(2026, 11, 27, 13, tzinfo=NY)) == date(2026, 11, 27)
    assert close_at(date(2026, 12, 24)).hour == 13
    with pytest.raises(ValueError, match="not reviewed"):
        market_state(datetime(2028, 1, 3, tzinfo=NY))


def chart(day=date(2026, 12, 4), quote_time=None, price="21.67", close="21.670000076"):
    bar = datetime(day.year, day.month, day.day, 3, tzinfo=NY)
    stamp = quote_time or close_at(day) + timedelta(seconds=1)
    return {
        "chart": {
            "error": None,
            "result": [
                {
                    "meta": {
                        "symbol": "^VIX",
                        "instrumentType": "INDEX",
                        "exchangeTimezoneName": "America/Chicago",
                        "dataGranularity": "1d",
                        "regularMarketTime": int(stamp.timestamp()),
                        "regularMarketPrice": price,
                    },
                    "timestamp": [int(bar.timestamp())],
                    "indicators": {"quote": [{"close": [close]}]},
                }
            ],
        }
    }


def test_chart_close_provenance():
    now = datetime(2026, 12, 6, tzinfo=UTC)
    item = normalize_chart(chart(), now)
    assert item.series_id == SID and item.key == "close:2026-12-04"
    assert Decimal(item.value) == Decimal("21.67")
    assert item.source_event_at == close_at(date(2026, 12, 4)) + timedelta(seconds=1)
    assert item.metadata["raw_daily_close"] == "21.670000076"
    assert item.metadata["price_type"] == "last_close"
    assert item.metadata["quote_corroborated"] is True
    assert item.metadata["automated_trading_allowed"] is False
    assert item.quality == Quality.STALE
    uncorroborated = normalize_chart(chart(price="22"), now)
    assert uncorroborated.metadata["price_type"] == "daily_close_candidate"
    assert uncorroborated.metadata["timestamp_semantics"] == "daily_bar_label"
    assert uncorroborated.value == "21.670000076"


def test_chart_intraday_last_quote_never_valid():
    now = datetime(2026, 12, 7, 12, tzinfo=NY)
    stamp = now - timedelta(seconds=1)
    item = normalize_chart(chart(quote_time=stamp, price="22.15"), now)
    assert item.metadata["price_type"] == "last_quote"
    assert item.source_event_at == stamp
    assert item.quality == Quality.UNKNOWN


def test_daily_close_survives_missing_optional_quote_metadata():
    now = datetime(2026, 12, 6, tzinfo=UTC)
    payload = chart()
    meta = payload["chart"]["result"][0]["meta"]
    del meta["regularMarketTime"]
    del meta["regularMarketPrice"]
    item = normalize_chart(payload, now)
    assert item.metadata["price_type"] == "daily_close_candidate"
    assert item.metadata["timestamp_semantics"] == "daily_bar_label"
    assert item.quality == Quality.STALE


def test_chart_missing_close_and_invalid_identity():
    now = datetime(2026, 12, 6, tzinfo=UTC)
    with pytest.raises(HistoryNotReady):
        normalize_chart(chart(day=date(2026, 12, 3)), now)
    bad = chart()
    bad["chart"]["result"][0]["meta"]["symbol"] = "VXX"
    with pytest.raises(ValueError, match="identity"):
        normalize_chart(bad, now)
    with pytest.raises(ValueError, match="invalid VIX quote"):
        normalize_chart(chart(quote_time=now + timedelta(seconds=1)), now)
