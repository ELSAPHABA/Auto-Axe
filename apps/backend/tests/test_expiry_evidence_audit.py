"""Test the offline CLI boundary, without repeating domain-only tests."""

import hashlib
import json
import subprocess
import sys
from dataclasses import asdict

import pytest
from test_expiry_cross_document import AS_OF, evidence

from autoaxe.entrypoints import expiry_evidence_audit as audit


def bundle():
    records, calendar = evidence()
    return json.loads(
        json.dumps(
            {
                "version": 1,
                "as_of": AS_OF,
                "records": [asdict(record) for record in records],
                "calendar": asdict(calendar),
            },
            default=lambda value: value.isoformat(),
        )
    )


def pack(data):
    raw = json.dumps(data).encode("utf-8")
    return raw, hashlib.sha256(raw).hexdigest()


def invoke(tmp_path, raw, digest=None):
    path = tmp_path / "private-evidence.json"
    path.write_bytes(raw)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "autoaxe.entrypoints.expiry_evidence_audit",
            "--evidence-file",
            str(path),
            "--evidence-sha256",
            digest or hashlib.sha256(raw).hexdigest(),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_complete_pinned_bundle_cli_reports_only_safe_metadata(tmp_path):
    raw, digest = pack(bundle())
    result = invoke(tmp_path, raw, digest)
    assert result.returncode == 0 and result.stderr == ""
    report = json.loads(result.stdout)
    assert report == {
        "bundle_sha256": digest,
        "audit_cutoff": AS_OF.isoformat(),
        "documents": 2,
        "missing": [],
        "consistent_and_complete": True,
        "source_authenticity_verified": False,
        "current_rights_verified": False,
        "promotion_authorized": False,
    }
    assert "SYNTHETIC-AM" not in result.stdout and "synthetic settlement" not in result.stdout


def test_incomplete_cli_exit_is_distinct_and_reports_missing_fields(tmp_path):
    data = bundle()
    data["calendar"] = None
    result = invoke(tmp_path, pack(data)[0])
    assert result.returncode == 3 and result.stderr == ""
    report = json.loads(result.stdout)
    assert report["missing"] == ["contract_calendar"]
    assert not report["consistent_and_complete"] and not report["promotion_authorized"]


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["records"][1]["claim"].update(last_trade_date="2026-12-18"),
        lambda d: d["records"][1].update(permission_version="2"),
        lambda d: d["records"][1].update(revision=True),
        lambda d: d["records"][1].update(available_at=1797336000),
        lambda d: d["records"][1].update(available_at="2026-12-15T11:00:00"),
        lambda d: d["records"][1].update(calendar_days_to_expiry=3),
        lambda d: d["records"][1]["claim"].update(source_url="https://evil.example/private"),
        lambda d: d["records"][1]["claim"].update(family_coverage=1),
        lambda d: d["calendar"].update(permission_version=True),
        lambda d: d["calendar"].update(sessions=["2026-12-18", "2026-12-17"]),
        lambda d: d.update(records=[]),
        lambda d: d.update(version=True),
        lambda d: d.update(unexpected="private-marker"),
    ],
)
def test_invalid_bundle_schema_and_conflicts(change):
    data = bundle()
    change(data)
    with pytest.raises(ValueError):
        audit.qualify(*pack(data))


@pytest.mark.parametrize(
    "raw",
    [
        b'{"version":1,"version":1}',
        b'{"version":NaN}',
        b'{"version":1,"x":1e999}',
        b'{"private-marker":',
        b"\xff",
        b" " * (audit.MAX_BYTES + 1),
    ],
)
def test_malformed_and_oversized_bundle_redacted_cli_failure(tmp_path, raw):
    result = invoke(tmp_path, raw)
    assert result.returncode == 1 and result.stdout == ""
    assert (
        result.stderr.strip()
        == "expiry evidence audit refused: invalid or inconsistent pinned bundle"
    )


def test_conflict_and_hash_mismatch_cli_exit_one(tmp_path):
    data = bundle()
    raw, digest = pack(data)
    result = invoke(tmp_path, raw + b" ", digest)
    assert result.returncode == 1 and not result.stdout
    data["records"][1]["claim"]["contract_ref"] = "private-conflict"
    result = invoke(tmp_path, pack(data)[0])
    assert result.returncode == 1 and not result.stdout
    assert "private-conflict" not in result.stderr
