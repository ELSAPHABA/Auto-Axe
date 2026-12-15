"""Offline qualification of historical evidence, independent of live staging."""

import hashlib
import json
from datetime import date, timedelta

import pytest

from autoaxe.entrypoints import fedwatch_capture_audit as tool


def snapshot():
    """Invented values and dates within the pinned day's historical horizon."""
    normalized, original = [], []
    for i in range(8):
        meeting_day = (date.fromisoformat(tool.CAPTURE_DAY) + timedelta(days=i + 1)).isoformat()
        rates, raw = [], []
        for j in range(6):
            low, high = 100 + 25 * j, 125 + 25 * j
            probability = "100" if j == 2 else "0"
            rates.append({"lower_bp": low, "upper_bp": high, "probability": probability})
            raw.append(
                {
                    "range": f"{low}-{high}" + (" (Current)" if j == 1 else ""),
                    "now": probability,
                }
            )
        normalized.append({"meeting_date": meeting_day, "probabilities": rates})
        original.append(
            {"meeting_date": meeting_day, "current_target": "125-150", "rate_probabilities": raw}
        )
    candidate = {
        "series_id": "US_FED_RATE_PROBABILITY",
        "value": "100",
        "source_event_at": None,
        "quality": "manual_review_required",
        "automated_trading_allowed": False,
        "details": {"current_lower_bp": 125, "current_upper_bp": 150, "meetings": normalized},
    }
    audit = {
        "portal": "cn",
        "capture_ok": True,
        "attempt_utc": tool.CAPTURE_DAY + "T10:00:01+00:00",
        "error_class": "none",
        "cause_class": "none",
        "diagnostics": {"checkpoint": "complete", "completed_meetings": 8},
    }
    daily = {
        "snapshot_date": tool.CAPTURE_DAY,
        "scrape_time": tool.CAPTURE_DAY + "T10:00:00+00:00",
        "source_url": tool.URL,
        "num_meetings": 8,
        "meetings": original,
    }
    return candidate, audit, daily


def test_original_day_check_has_metadata_only_and_no_live_authorization():
    report = tool._check_snapshot(*snapshot())
    assert report["historical_proof_valid"] is True
    assert report["evidence_scope"] == "historical_local_capture"
    assert report["meetings"] == 8 and report["bins"] == 48
    assert report["source_event_at_present"] is False
    assert report["automated_trading_allowed"] is False
    assert report["current_source_rights"] == "unverified"
    assert report["live_replay_authorized"] is False
    assert not report["database_write"] and not report["broker_request"]
    assert not report["network_access"]
    assert not ({"value", "details", "probabilities", "raw", "candidate"} & report.keys())


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c, a, d: c.update(automated_trading_allowed=True),
        lambda c, a, d: c.update(source_event_at=d["scrape_time"]),
        lambda c, a, d: c["details"].update(captured_at=d["scrape_time"]),
        lambda c, a, d: c.update(value="0"),
        lambda c, a, d: a.update(portal="ko"),
        lambda c, a, d: a["diagnostics"].update(completed_meetings=7),
        lambda c, a, d: a.update(attempt_utc=tool.CAPTURE_DAY + "T10:03:00+00:00"),
        lambda c, a, d: d.update(scrape_time=tool.CAPTURE_DAY + "T10:00:00"),
        lambda c, a, d: d.update(source_url="https://example.invalid"),
        lambda c, a, d: d["meetings"][0].update(meeting_date="2026-12-20"),
        lambda c, a, d: d["meetings"][0]["rate_probabilities"][0].update(range="200-225"),
        lambda c, a, d: d["meetings"][0]["rate_probabilities"][1].update(range="125-150"),
        lambda c, a, d: d["meetings"][0]["rate_probabilities"][2].update(now="99"),
        lambda c, a, d: d["meetings"].pop(),
        lambda c, a, d: c["details"]["meetings"][0].update(meeting_date="2026-12-06"),
    ],
)
def test_historical_contract_rejects_inconsistent_evidence(mutate):
    objects = snapshot()
    mutate(*objects)
    with pytest.raises(ValueError):
        tool._check_snapshot(*objects)


def test_pinned_reader_rejects_missing_tampered_oversized_or_invalid_json(tmp_path):
    path = tmp_path / "proof.json"
    raw = b'{"sample":true}'
    digest = hashlib.sha256(raw).hexdigest()
    with pytest.raises(FileNotFoundError):
        tool._read_pinned(tmp_path, path.name, digest)
    path.write_bytes(raw)
    assert tool._read_pinned(tmp_path, path.name, digest) == {"sample": True}
    path.write_bytes(raw + b"\n")
    with pytest.raises(ValueError, match="digest mismatch"):
        tool._read_pinned(tmp_path, path.name, digest)
    raw = b" " * (tool.MAX_BYTES + 1)
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="digest mismatch"):
        tool._read_pinned(tmp_path, path.name, hashlib.sha256(raw).hexdigest())
    raw = b'{"sample":true,"sample":false}'
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="duplicate JSON key"):
        tool._read_pinned(tmp_path, path.name, hashlib.sha256(raw).hexdigest())


def test_cli_only_audits_exact_paths_and_prints_no_candidate(tmp_path, monkeypatch, capsys):
    # Synthetic artifacts use synthetic pins only within this test.
    pins = {}
    for relative, obj in zip(tool.PINS, snapshot(), strict=True):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(obj).encode()
        path.write_bytes(raw)
        pins[relative] = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(tool, "PINS", pins)
    monkeypatch.setattr("sys.argv", ["audit", "--capture-dir", str(tmp_path)])
    tool.main()
    output = json.loads(capsys.readouterr().out)
    assert output["artifact_sha256"] == pins
    assert output["historical_proof_valid"]
    assert "candidate" not in output and "value" not in output
    (tmp_path / next(iter(pins))).write_bytes(b"private value never printed")
    with pytest.raises(SystemExit, match="missing or invalid pinned proof"):
        tool.main()
    assert capsys.readouterr().out == ""
