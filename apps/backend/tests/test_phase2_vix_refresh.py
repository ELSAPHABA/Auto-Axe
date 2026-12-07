import base64
import importlib
import json
from datetime import UTC, datetime, timedelta

import pytest

from autoaxe.adapters.providers import normalize_yahoo
from autoaxe.adapters.vix_ws import decode_frame, normalize_quote
from autoaxe.application.vix_refresh import TTL_SECONDS, refresh_vix
from autoaxe.domain.catalog import catalog
from autoaxe.domain.market import Quality
from autoaxe.infrastructure.market_store import PermissionDenied

NOW = datetime(2026, 11, 27, 10, tzinfo=UTC)


def quote(age):
    return {
        "id": "^VIX",
        "price": 20.5,
        "time": int((NOW - timedelta(seconds=age)).timestamp() * 1000),
    }


def test_quote_ttl_and_unverified_not_live():
    assert catalog()["VIX"].ttl == catalog()["VIX_YAHOO_WS"].ttl == TTL_SECONDS == 10
    assert normalize_quote(quote(0), NOW).quality == Quality.UNKNOWN
    assert normalize_quote(quote(10), NOW).quality == Quality.UNKNOWN
    assert normalize_quote(quote(10.001), NOW).quality == Quality.STALE
    with pytest.raises(ValueError, match="future"):
        normalize_quote(quote(-1), NOW)
    assert (
        normalize_yahoo("VIX", symbol="^VIX", close=20, stamp=NOW, received=NOW).quality
        == Quality.UNKNOWN
    )


def test_yahoo_cboe_index_fifteen_minute_delay_cannot_satisfy_ten_second_ttl():
    # The 2026-12-07 real ^VIX WS frames had an age of ~901–902 seconds,
    # consistent with Yahoo's published 15-minute Cboe Indices delay.
    item = normalize_quote(quote(902), NOW)
    assert item.source_event_at == NOW - timedelta(seconds=902)
    assert item.quality == Quality.STALE
    assert item.metadata["live_verified"] is False
    assert item.metadata["session_verified"] is False


@pytest.mark.parametrize(
    "change", [{"id": "VXX"}, {"time": 0}, {"time": True}, {"price": "NaN"}, {"price": 0}]
)
def test_quote_rejects_invalid(change):
    with pytest.raises(ValueError):
        normalize_quote({**quote(0), **change}, NOW)


def test_actual_installed_protobuf_schema_fixture():
    protobuf = importlib.import_module("yfinance.pricing_pb2")
    msg = protobuf.PricingData(id="^VIX", time=quote(1)["time"], price=20.5)
    raw = json.dumps({"message": base64.b64encode(msg.SerializeToString()).decode()})
    result = decode_frame(raw, NOW)
    assert result is not None and result.value == "20.5"
    assert result.source_event_at == NOW - timedelta(seconds=1)
    assert result.quality == Quality.UNKNOWN
    assert decode_frame("{}", NOW) is None
    with pytest.raises(ValueError):
        decode_frame('{"message":"invalid!"}', NOW)


@pytest.mark.asyncio
async def test_default_disabled_before_db():
    with pytest.raises(PermissionDenied):
        await refresh_vix("not a dsn")
