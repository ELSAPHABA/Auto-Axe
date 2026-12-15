"""Synthetic evidence qualification; never provider calls or integration DB."""

import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta

import pytest

from autoaxe.adapters.equity_http import CHART
from autoaxe.domain.equity_calendar import CALENDAR_VERSION, load_calendar
from autoaxe.domain.volume import NEW_YORK
from autoaxe.entrypoints import equity_bar_audit as audit

RECEIVED = datetime(2026, 11, 30, 22, tzinfo=UTC)
REVIEWED = RECEIVED + timedelta(days=1)
CAL = load_calendar()


def evidence(start=date(2026, 11, 25), end=date(2026, 11, 30)):
    days = [
        start + timedelta(days=i)
        for i in range((end - start).days + 1)
        if CAL.close("NVDA", start + timedelta(days=i)) is not None
    ]
    n = len(days)
    chart = {
        "chart": {
            "error": None,
            "result": [
                {
                    "meta": {
                        "symbol": "NVDA",
                        "currency": "USD",
                        "exchangeTimezoneName": "America/New_York",
                        "dataGranularity": "1d",
                    },
                    "timestamp": [
                        int(datetime.combine(d, time(9, 30), NEW_YORK).timestamp()) for d in days
                    ],
                    "indicators": {
                        "quote": [
                            {
                                "open": [100] * n,
                                "high": [110] * n,
                                "low": [90] * n,
                                "close": [100] * n,
                                "volume": [500] * n,
                            }
                        ],
                        "adjclose": [{"adjclose": [50] * n}],
                    },
                }
            ],
        }
    }
    doc = {
        "version": 1,
        "symbol": "NVDA",
        "source_url": CHART + "/NVDA",
        "start": start.isoformat(),
        "end": end.isoformat(),
        "received_at": RECEIVED.isoformat(),
        "reviewed_at": REVIEWED.isoformat(),
        "rights_evidence_ref": "synthetic rights reference",
        "reviewer_ref": "synthetic reviewer",
        "regular_session_evidence_ref": "synthetic regular session",
        "adjustment_evidence_ref": "synthetic corporate action",
        "adjustment_generation": "synthetic-generation-v1",
        "timestamp_basis": "regular_open",
        "sessions": {
            day.isoformat(): {
                "finality_ref": "synthetic finality " + day.isoformat(),
                "raw_close": "100",
                "adjusted_close": "50",
                "calendar_version": CALENDAR_VERSION,
            }
            for day in days
        },
    }
    return chart, doc


def pack(chart, doc):
    raw = json.dumps(chart).encode()
    doc = {**doc, "raw_sha256": hashlib.sha256(raw).hexdigest()}
    manifest = json.dumps(doc).encode()
    return raw, manifest, hashlib.sha256(manifest).hexdigest()


def result(chart, doc, cutoff=REVIEWED):
    return audit.qualify(*pack(chart, doc), CAL, cutoff)


def test_exact_review_bound_original_with_early_close_and_holiday():
    chart, doc = evidence()
    report = result(chart, doc)
    assert report["sessions"] == 3  # Thanksgiving, weekend excluded
    assert report["available_before_review"] == 0
    assert report["available_at_review"] == 3
    assert report["valid_feature_names_for_supplied_interval"] == []
    assert report["complete_supplied_interval"]
    assert not report["current_rights_verified"]
    assert not report["actual_provider_finality_independently_verified"]
    assert not report["promotion_authorized"] and not report["historical_backfill_valid"]
    assert "bars" not in report and "close" not in report and "rights_evidence_ref" not in report


def test_complete_200_session_interval_all_features_warm():
    end = date(2026, 11, 30)
    start = end
    count = 1
    while count < 200:
        start -= timedelta(days=1)
        if CAL.close("NVDA", start) is not None:
            count += 1
    report = result(*evidence(start, end))
    assert report["sessions"] == 200
    features = report["valid_feature_names_for_supplied_interval"]
    assert set(features) == {
        "SMA_5",
        "SMA_20",
        "SMA_60",
        "SMA_120",
        "SMA_200",
        "EMA_12",
        "EMA_26",
        "HIGH_5D",
        "HIGH_10D",
        "HIGH_20D",
        "LOW_5D",
        "LOW_10D",
        "LOW_20D",
    }


def test_manifest_and_raw_pins_reject_tamper():
    raw, manifest, digest = pack(*evidence())
    with pytest.raises(ValueError, match="hash"):
        audit.qualify(raw + b" ", manifest, digest, CAL, REVIEWED)
    with pytest.raises(ValueError, match="hash"):
        audit.qualify(raw, manifest + b" ", digest, CAL, REVIEWED)


@pytest.mark.parametrize(
    "change",
    [
        lambda c, d: d.update(source_url=CHART + "/QLD"),
        lambda c, d: d.update(rights_evidence_ref=""),
        lambda c, d: d.update(adjustment_evidence_ref=""),
        lambda c, d: d.update(timestamp_basis="guessed"),
        lambda c, d: d.update(reviewed_at=(RECEIVED - timedelta(seconds=1)).isoformat()),
        lambda c, d: d.update(received_at="2026-11-30T20:59:59+00:00"),
        lambda c, d: d["sessions"].pop("2026-11-27"),
        lambda c, d: d["sessions"]["2026-11-27"].update(finality_ref=""),
        lambda c, d: d["sessions"]["2026-11-27"].update(adjusted_close="51"),
        lambda c, d: d["sessions"]["2026-11-27"].update(calendar_version="wrong"),
        lambda c, d: c["chart"]["result"][0]["meta"].update(symbol="QLD"),
        lambda c, d: c["chart"]["result"][0]["timestamp"].reverse(),
        lambda c, d: c["chart"]["result"][0]["timestamp"].pop(),
        lambda c, d: c["chart"]["result"][0]["indicators"]["quote"][0]["close"].__setitem__(
            0, None
        ),
        lambda c, d: c["chart"]["result"][0]["indicators"]["quote"][0]["high"].__setitem__(0, 80),
        lambda c, d: c["chart"]["result"][0]["indicators"]["quote"][0]["volume"].__setitem__(
            0, 1.5
        ),
        lambda c, d: c["chart"]["result"][0]["indicators"]["adjclose"][0]["adjclose"].__setitem__(
            0, 0
        ),
    ],
)
def test_inconsistent_receipt_finality_adjustment_and_original_rejected(change):
    chart, doc = evidence()
    change(chart, doc)
    with pytest.raises(ValueError):
        result(chart, doc)


def test_review_not_available_at_earlier_cutoff():
    with pytest.raises(ValueError, match="cutoff"):
        result(*evidence(), cutoff=REVIEWED - timedelta(microseconds=1))


def test_early_close_receipt_boundary():
    chart, doc = evidence(date(2026, 11, 27), date(2026, 11, 27))
    doc["received_at"] = "2026-11-27T17:59:59+00:00"
    with pytest.raises(ValueError, match="predates"):
        result(chart, doc)
    doc["received_at"] = "2026-11-27T18:00:00+00:00"
    assert result(chart, doc)["sessions"] == 1


def test_cli_explicit_local_bytes_and_redacted_failure(tmp_path, monkeypatch, capsys):
    raw, manifest, digest = pack(*evidence())
    chart_file, evidence_file = tmp_path / "chart.json", tmp_path / "review.json"
    chart_file.write_bytes(raw)
    evidence_file.write_bytes(manifest)
    monkeypatch.setattr(
        "sys.argv",
        [
            "audit",
            "--chart-file",
            str(chart_file),
            "--evidence-file",
            str(evidence_file),
            "--evidence-sha256",
            digest,
            "--cutoff",
            REVIEWED.isoformat(),
        ],
    )
    audit.main()
    assert json.loads(capsys.readouterr().out)["sessions"] == 3
    chart_file.write_bytes(b"private invalid contents")
    with pytest.raises(SystemExit, match="inconsistent proof"):
        audit.main()
    assert capsys.readouterr().out == ""
