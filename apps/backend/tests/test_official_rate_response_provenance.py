"""New exact response provenance and malformed official-rate boundaries."""

import hashlib
import json
from datetime import UTC, datetime

import httpx
import pytest

from autoaxe.adapters.official_releases import ECB_KEY
from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.application.official_poll import fetch_release

NOW = datetime(2026, 12, 15, tzinfo=UTC)
ECB = (f"KEY,TIME_PERIOD,OBS_VALUE,UNIT,UNIT_MULT\n{ECB_KEY},2026-12-14,2.50,PCPA,0\n").encode()
BOJ = {
    "STATUS": 200,
    "NEXTPOSITION": None,
    "PARAMETER": {"DB": "FM01"},
    "RESULTSET": [
        {
            "SERIES_CODE": "STRDCLUCON",
            "UNIT": "percent per annum",
            "FREQUENCY": "DAILY",
            "VALUES": {"SURVEY_DATES": [20261214], "VALUES": [0.721]},
        }
    ],
}


def collect(task, raw, media, encoding="identity"):
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                content=raw,
                headers={"content-type": media, "content-encoding": encoding},
            )
        ),
        trust_env=False,
    ) as client:
        return fetch_release(task, client, lambda: None, clock=lambda: NOW)


def test_exact_response_digest_and_decimal_value():
    raw = json.dumps(BOJ).encode().replace(b"0.721", b"0.721000000000000000001")
    (row,) = collect("boj_effective", raw, "application/json")
    assert row.actual == "0.721000000000000000001"
    assert row.response_sha256 == hashlib.sha256(raw).hexdigest()
    assert row.capture_permission_version is None
    assert row.released_at is None and row.available_at == NOW
    (row,) = collect("ecb_dfr", ECB, "text/csv")
    assert row.actual == "2.5"
    assert row.response_sha256 == hashlib.sha256(ECB).hexdigest()


@pytest.mark.parametrize(
    "raw",
    [
        ECB.replace(b"PCPA", b"USD"),
        ECB.replace(b"PCPA,0", b"PCPA,3"),
        ECB.replace(b"UNIT,UNIT_MULT", b"UNIT,UNIT"),
        ECB.replace(b"PCPA,0", b"PCPA"),
        ECB.replace(b"PCPA,0", b"PCPA,0,extra"),
        ECB.replace(b"2.50", b"2,500"),
        ECB.replace(b"2.50", b"NaN"),
        ECB.replace(b"2026-12-14", b"20261214"),
        ECB.replace(b"UNIT_MULT\n", b"UNIT_MULT,OBS_STATUS\n").replace(b"PCPA,0\n", b"PCPA,0,P\n"),
    ],
)
def test_ecb_rejects_contradictory_metadata_and_shape(raw):
    with pytest.raises(OfficialSourceError):
        collect("ecb_dfr", raw, "text/csv")


@pytest.mark.parametrize(
    "case", ["duplicate_key", "duplicate_date", "bool", "bad_date", "bad_unit", "malformed"]
)
def test_boj_rejects_ambiguous_response(case):
    payload = json.loads(json.dumps(BOJ))
    row = payload["RESULTSET"][0]
    if case == "duplicate_date":
        row["VALUES"] = {"SURVEY_DATES": [20261214, 20261214], "VALUES": [None, 0.7]}
    elif case == "bool":
        row["VALUES"]["VALUES"] = [True]
    elif case == "bad_date":
        row["VALUES"]["SURVEY_DATES"] = [2026121]
    elif case == "bad_unit":
        row["UNIT"] = "USD"
    elif case == "malformed":
        payload["RESULTSET"] = [None]
    raw = json.dumps(payload).encode()
    if case == "duplicate_key":
        raw = raw.replace(b'"STATUS": 200', b'"STATUS": 403, "STATUS": 200')
    with pytest.raises(OfficialSourceError):
        collect("boj_effective", raw, "application/json")
