"""BLS malformed official responses must enter the existing failure circuit."""

import json
from datetime import UTC, datetime

import httpx
import pytest

from autoaxe.application.official_macro import OfficialSourceError, collect_bls_v1

NOW = datetime(2026, 12, 15, tzinfo=UTC)
ID = "CUUR0000SA0"


def collect(raw):
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=raw, headers={"content-type": "application/json"})
        ),
        trust_env=False,
    ) as client:
        return collect_bls_v1(client, authorize=lambda: None, series_ids=(ID,), received_at=NOW)


def payload(series):
    return json.dumps({"status": "REQUEST_SUCCEEDED", "Results": {"series": series}}).encode()


@pytest.mark.parametrize(
    "raw",
    [
        b'{"status":"REQUEST_SUCCEEDED","Results":null}',
        b'{"status":"REQUEST_SUCCEEDED","Results":[]}',
        payload([None]),
        payload([{"seriesID": ID, "data": {"period": "M11"}}]),
        payload([{"seriesID": ID, "data": [None]}]),
        payload([{"seriesID": ID, "data": [{"period": "M11", "year": "2026", "value": None}]}]),
        payload([{"seriesID": ID, "data": [{"period": "M11", "year": "2026", "value": ""}]}]),
        payload([{"seriesID": ID, "data": [{"period": "M11", "year": "2026", "value": 336.04}]}]),
        payload(
            [
                {"seriesID": ID, "data": [{"period": "M11", "year": "2026", "value": "336.04"}]},
                {"seriesID": ID, "data": []},
            ]
        ),
        b'{"status":"REQUEST_FAILED","status":"REQUEST_SUCCEEDED","Results":{"series":['
        b'{"seriesID":"CUUR0000SA0","data":[{"period":"M11","year":"2026","value":"336.04"}]}]}}',
        b'{"status":"REQUEST_SUCCEEDED","Results":{"series":[{"seriesID":"CUUR0000SA0",'
        b'"data":[{"period":"M11","year":"2026","value":"1","value":"336.04"}]}]}}',
    ],
)
def test_malformed_bls_never_yields_candidates(raw):
    with pytest.raises(OfficialSourceError):
        collect(raw)


def test_explicit_missing_observation_still_null():
    rows = collect(
        payload(
            [
                {
                    "seriesID": ID,
                    "data": [
                        {"period": "M11", "year": "2026", "value": "-"},
                    ],
                }
            ]
        )
    )
    assert len(rows) == 1 and rows[0].actual is None
    assert rows[0].released_at is None and rows[0].available_at == NOW
