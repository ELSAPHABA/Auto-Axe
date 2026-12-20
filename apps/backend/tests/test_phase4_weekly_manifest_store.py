"""Persist and replay approved synthetic weekly manifests without external data."""

import subprocess
import sys
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest
from test_phase4_weekly_manifest import CUT, ROWS, build
from test_phase4_weekly_research import FRI, MON_OPEN, SERIES

from autoaxe.domain.weekly_manifest import WeeklyManifest, replay_weekly_manifest
from autoaxe.infrastructure import weekly_manifest_store as store


def test_file_round_trip_across_process_and_replay(tmp_path):
    # Non-ASCII inputs prove this is exact UTF-8 bytes, not platform text encoding.
    rows = (replace(ROWS[0], ref="금요일"), *ROWS[1:])
    expected = build(rows)
    path = store.write_weekly_manifest(tmp_path, expected)
    assert path == tmp_path / f"{expected.sha256}.json"
    restored = subprocess.check_output(
        [
            sys.executable,
            "-c",
            "import sys; from pathlib import Path; "
            "from autoaxe.infrastructure.weekly_manifest_store import read_weekly_manifest; "
            "sys.stdout.buffer.write(read_weekly_manifest(Path(sys.argv[1]), sys.argv[2])"
            ".canonical_json.encode('utf-8'))",
            str(tmp_path),
            expected.sha256,
        ]
    )
    assert restored == path.read_bytes() == expected.canonical_json.encode("utf-8")
    loaded = store.read_weekly_manifest(tmp_path, expected.sha256)
    assert (
        replay_weekly_manifest(loaded, expected.sha256, FRI.date(), SERIES, FRI, CUT, rows[::-1])
        == expected
    )
    with pytest.raises(ValueError, match="pinned evidence"):
        replay_weekly_manifest(loaded, expected.sha256, FRI.date(), SERIES, FRI, MON_OPEN, rows)


def test_cutoffs_coexist_and_repeated_write_is_idempotent(tmp_path):
    early, final = build(cutoff=MON_OPEN), build()
    old_path = store.write_weekly_manifest(tmp_path, early)
    new_path = store.write_weekly_manifest(tmp_path, final)
    assert new_path != old_path
    assert store.write_weekly_manifest(tmp_path, early) == old_path
    assert store.read_weekly_manifest(tmp_path, early.sha256) == early
    assert store.read_weekly_manifest(tmp_path, final.sha256) == final
    assert set(tmp_path.iterdir()) == {old_path, new_path}


def test_tampered_bytes_rejected_and_not_overwritten(tmp_path):
    original = build()
    path = store.write_weekly_manifest(tmp_path, original)
    edited = path.read_bytes().replace(b'"monday-close"', b'"monday-alter"')
    assert len(edited) == path.stat().st_size and edited != path.read_bytes()
    path.write_bytes(edited)
    with pytest.raises(ValueError, match="checksum mismatch"):
        store.read_weekly_manifest(tmp_path, original.sha256)
    with pytest.raises(ValueError, match="checksum mismatch"):
        store.write_weekly_manifest(tmp_path, original)
    assert path.read_bytes() == edited
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("checksum", ["../outside", "A" * 64, "a" * 63, "a" * 64 + "\n"])
def test_invalid_checksum_never_names_a_file(tmp_path, checksum):
    with pytest.raises(ValueError, match="invalid weekly manifest checksum"):
        store.read_weekly_manifest(tmp_path, checksum)
    with pytest.raises(ValueError, match="invalid weekly manifest checksum"):
        store.write_weekly_manifest(tmp_path, replace(build(), sha256=checksum))
    assert list(tmp_path.iterdir()) == []


def test_empty_and_multibyte_oversize_rejected_on_write_and_read(tmp_path):
    for raw in ("", "é" * (store.MAX_WEEKLY_MANIFEST_BYTES // 2 + 1)):
        payload = raw.encode("utf-8")
        checksum = sha256(payload).hexdigest()
        with pytest.raises(ValueError, match="size out of bounds"):
            store.write_weekly_manifest(tmp_path, WeeklyManifest(raw, checksum))
        assert list(tmp_path.iterdir()) == []
        path = tmp_path / f"{checksum}.json"
        path.write_bytes(payload)
        with pytest.raises(ValueError, match="size out of bounds"):
            store.read_weekly_manifest(tmp_path, checksum)
        path.unlink()


def test_bad_writer_checksum_and_missing_artifact_do_not_fall_back(tmp_path):
    current = build()
    store.write_weekly_manifest(tmp_path, current)
    missing = build(cutoff=MON_OPEN)
    with pytest.raises(ValueError, match="checksum mismatch"):
        store.write_weekly_manifest(tmp_path, replace(current, sha256=missing.sha256))
    with pytest.raises(FileNotFoundError):
        store.read_weekly_manifest(tmp_path, missing.sha256)
    assert store.read_weekly_manifest(tmp_path, current.sha256) == current


def test_publication_failure_removes_only_own_staging_file(tmp_path, monkeypatch):
    previous = store.write_weekly_manifest(tmp_path, build(cutoff=MON_OPEN))

    def deny_link(staging: Path, final: Path) -> None:
        assert staging.is_file() and not final.exists()
        raise OSError("fixture publication failure")

    with monkeypatch.context() as patch:
        patch.setattr(store.os, "link", deny_link)
        with pytest.raises(OSError, match="fixture publication failure"):
            store.write_weekly_manifest(tmp_path, build())
    assert list(tmp_path.iterdir()) == [previous]
    assert store.write_weekly_manifest(tmp_path, build()).is_file()


def test_exact_byte_limit_and_one_extra_byte(tmp_path, monkeypatch):
    manifest = build()
    payload = manifest.canonical_json.encode("utf-8")
    monkeypatch.setattr(store, "MAX_WEEKLY_MANIFEST_BYTES", len(payload))
    path = store.write_weekly_manifest(tmp_path, manifest)
    assert store.read_weekly_manifest(tmp_path, manifest.sha256) == manifest
    path.write_bytes(payload + b"\n")
    with pytest.raises(ValueError, match="size out of bounds"):
        store.read_weekly_manifest(tmp_path, manifest.sha256)
