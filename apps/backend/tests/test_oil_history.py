"""Oil Chart and conservative NYMEX collection calendar fixtures."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from autoaxe.adapters.oil_http import HISTORY, normalize_chart
from autoaxe.domain.market import Quality
from autoaxe.domain.oil_calendar import market_open

KST = ZoneInfo("Asia/Seoul")


@pytest.mark.parametrize(
    "when,expected",
    [
        ("2026-12-06T12:00:00", False),
        ("2026-12-07T07:59:59", False),
        ("2026-12-07T08:00:00", True),
        ("2026-12-08T07:00:00", False),
        ("2026-12-08T08:00:00", True),
        ("2026-07-06T06:59:59", False),
        ("2026-07-06T07:00:00", True),
        ("2026-12-25T08:00:00", False),
        ("2026-11-27T08:00:00", False),
        ("2028-01-05T12:00:00", False),
    ],
)
def test_calendar(when, expected):
    assert market_open(datetime.fromisoformat(when).replace(tzinfo=KST)) is expected


def fixture(oil, *, price="83.15", close="83.1500015258789"):
    return {
        "chart": {
            "error": None,
            "result": [
                {
                    "meta": {
                        "symbol": "CL=F" if oil == "WTI" else "BZ=F",
                        "currency": "USD",
                        "exchangeName": "NYM",
                        "instrumentType": "FUTURE",
                        "exchangeTimezoneName": "America/New_York",
                        "dataGranularity": "1d",
                        "regularMarketTime": 1796421598,
                        "regularMarketPrice": price,
                    },
                    "timestamp": [1796360400],
                    "indicators": {"quote": [{"close": [close]}]},
                }
            ],
        }
    }


@pytest.mark.parametrize("oil", ["WTI", "BRENT"])
def test_close(oil):
    now = datetime(2026, 12, 6, tzinfo=UTC)
    item = normalize_chart(oil, fixture(oil), now)
    assert item.series_id == HISTORY[oil]
    assert item.key == "close:2026-12-04"
    assert Decimal(item.value) == Decimal("83.15")
    assert item.source_event_at == datetime.fromtimestamp(1796421598, UTC)
    assert item.quality == Quality.STALE
    assert item.metadata["price_type"] == "last_close"
    assert item.metadata["automated_trading_allowed"] is False
    assert item.metadata["contract_month_verified"] is False


def test_missing_optional_quote_and_wrong_identity():
    now = datetime(2026, 12, 6, tzinfo=UTC)
    data = fixture("WTI")
    del data["chart"]["result"][0]["meta"]["regularMarketTime"]
    item = normalize_chart("WTI", data, now)
    assert item.metadata["price_type"] == "daily_close_candidate"
    assert item.metadata["timestamp_semantics"] == "daily_bar_label"
    with pytest.raises(ValueError, match="identity"):
        normalize_chart("BRENT", data, now)


def test_open_quote_unknown_and_future_rejection():
    now = datetime(2026, 12, 7, 18, tzinfo=UTC)
    data = fixture("WTI")
    data["chart"]["result"][0]["meta"]["regularMarketTime"] = int(
        (now - timedelta(seconds=1)).timestamp()
    )
    item = normalize_chart("WTI", data, now)
    assert item.metadata["price_type"] == "last_quote"
    assert item.quality == Quality.UNKNOWN
    data["chart"]["result"][0]["meta"]["regularMarketTime"] = int(
        (now + timedelta(seconds=1)).timestamp()
    )
    with pytest.raises(ValueError, match="invalid oil quote"):
        normalize_chart("WTI", data, now)
