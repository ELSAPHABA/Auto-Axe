"""Trusted-directory weekly dataset snapshots. All raw prices and failures are fixtures."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier

import pytest
from test_phase4_weekly_dataset import RAW, A, _build, _decode, _desc, _json, _sha, _verify
from test_phase4_weekly_research import LATE, MON_CLOSE, MON_OPEN, OPEN_FIX, C, F

from autoaxe.domain.weekly_dataset import WeeklyDatasetStaging
from autoaxe.infrastructure.weekly_dataset_store import read_weekly_dataset, write_weekly_dataset


def _paths(root, s):
    return (
        root / f"weekly-features-{_sha(s.feature_bytes)}.jsonl",
        root / f"weekly-labels-{_sha(s.label_bytes)}.jsonl",
        root / f"weekly-dataset-{s.manifest_sha256}.json",
    )


def _three(s):
    return s.feature_bytes, s.label_bytes, s.manifest_bytes


def _lines(records):
    return b"".join(_json(row) + b"\n" for row in records)


def _stages():
    raw = (F, OPEN_FIX, C)
    early = _build(raw, (A,), MON_OPEN)
    final = _build(raw, (A,), MON_CLOSE + LATE)
    unrelated = _build((replace(F, ref="distinct-friday"), OPEN_FIX, C), (A,), MON_CLOSE + LATE)
    return early, final, unrelated


def _forge(s, f=None, label_blob=None, alter_manifest=None):
    f = s.feature_bytes if f is None else f
    label_blob = s.label_bytes if label_blob is None else label_blob
    manifest = json.loads(s.manifest_bytes)
    manifest["tables"] = {
        "features": _desc("features.jsonl", f),
        "labels": _desc("labels.jsonl", label_blob),
    }
    if alter_manifest:
        alter_manifest(manifest)
    raw = _json(manifest)
    return WeeklyDatasetStaging(f, label_blob, raw, _sha(raw))


def _plant(root, s):
    for path, payload in zip(_paths(root, s), _three(s), strict=True):
        path.write_bytes(payload)


def _assert_rejected_in_both_directions(root, malformed):
    # A fresh digest on newly encoded bytes does not make an invalid schema valid.
    sentinel = root / "unrelated.keep"
    sentinel.write_bytes(b"unchanged")
    with pytest.raises(ValueError):
        write_weekly_dataset(root, malformed)
    assert set(root.iterdir()) == {sentinel}
    _plant(root, malformed)
    with pytest.raises(ValueError):
        read_weekly_dataset(root, malformed.manifest_sha256)
    assert sentinel.read_bytes() == b"unchanged"


def test_publish_two_cutoffs_reuses_immutable_friday_content_and_read_preserves_exact_bytes(
    tmp_path,
):
    early, final, _ = _stages()
    assert _paths(tmp_path, early)[0] == _paths(tmp_path, final)[0]
    assert _paths(tmp_path, early)[1:] != _paths(tmp_path, final)[1:]
    early_marker = write_weekly_dataset(tmp_path, early)
    assert early_marker == _paths(tmp_path, early)[2]
    feature = _paths(tmp_path, early)[0]
    unchanged = (feature.stat().st_ino, feature.stat().st_mtime_ns)
    assert write_weekly_dataset(tmp_path, final) == _paths(tmp_path, final)[2]
    assert write_weekly_dataset(tmp_path, early) == early_marker
    for stage in (early, final):
        loaded = read_weekly_dataset(tmp_path, stage.manifest_sha256)
        assert loaded == stage
        assert tuple(p.read_bytes() for p in _paths(tmp_path, stage)) == _three(stage)
    assert set(tmp_path.iterdir()) == set(_paths(tmp_path, early) + _paths(tmp_path, final))
    assert len(set(tmp_path.iterdir())) == 5
    assert (feature.stat().st_ino, feature.stat().st_mtime_ns) == unchanged


def test_empty_snapshot_uses_distinct_typed_paths_and_partial_weeks_replay_from_raw(tmp_path):
    empty = _build((), ())
    write_weekly_dataset(tmp_path, empty)
    feature_path, label_path, _ = _paths(tmp_path, empty)
    assert (
        feature_path != label_path and feature_path.read_bytes() == label_path.read_bytes() == b""
    )
    assert read_weekly_dataset(tmp_path, empty.manifest_sha256) == empty
    partial = _build(RAW)
    write_weekly_dataset(tmp_path, partial)
    loaded = read_weekly_dataset(tmp_path, partial.manifest_sha256)
    # The second date has no Friday feature but DOES have a separately known intraday label.
    assert _decode(loaded.feature_bytes)[1]["status"] == "UNKNOWN"
    assert _decode(loaded.label_bytes)[5]["status"] == "KNOWN"
    assert _verify(loaded, partial.manifest_sha256) == partial


@pytest.mark.parametrize("stop", [0, 1, 2], ids=["first-table", "between-tables", "before-marker"])
def test_fault_at_each_publication_boundary_keeps_previous_marker_valid_and_allows_retry(
    tmp_path, monkeypatch, stop
):
    prior, _, new = _stages()
    prior_paths, new_paths = _paths(tmp_path, prior), _paths(tmp_path, new)
    write_weekly_dataset(tmp_path, prior)
    sentinel = tmp_path / ".weekly-somebody-else.tmp"
    sentinel.write_bytes(b"owned by someone else")
    destinations = []
    link = os.link

    def failing_link(src, dst, *args, **kwargs):
        dst = Path(dst)
        destinations.append(dst)
        assert read_weekly_dataset(tmp_path, prior.manifest_sha256) == prior
        with pytest.raises(FileNotFoundError):
            read_weekly_dataset(tmp_path, new.manifest_sha256)
        if dst == new_paths[stop]:
            raise OSError("test interruption before publishing selected new object")
        return link(src, dst, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(os, "link", failing_link)
        with pytest.raises(OSError, match="test interruption"):
            write_weekly_dataset(tmp_path, new)
    assert destinations == list(new_paths[: stop + 1])
    assert read_weekly_dataset(tmp_path, prior.manifest_sha256) == prior
    with pytest.raises(FileNotFoundError):
        read_weekly_dataset(tmp_path, new.manifest_sha256)
    remaining = set(tmp_path.iterdir()) - set(prior_paths) - {sentinel}
    assert remaining <= set(new_paths[:stop])  # Valid already-published orphans may remain.
    for path, data in zip(new_paths, _three(new), strict=True):
        if path in remaining:
            assert path.read_bytes() == data
    assert write_weekly_dataset(tmp_path, new) == new_paths[2]
    assert read_weekly_dataset(tmp_path, new.manifest_sha256) == new
    assert sentinel.read_bytes() == b"owned by someone else"
    assert set(tmp_path.iterdir()) == set(new_paths + prior_paths) | {sentinel}


def test_reader_cannot_discover_unpublished_pair_even_when_both_objects_are_complete(tmp_path):
    first, _, new = _stages()
    write_weekly_dataset(tmp_path, first)
    a, b, marker = _paths(tmp_path, new)
    a.write_bytes(new.feature_bytes)
    b.write_bytes(new.label_bytes)
    with pytest.raises(FileNotFoundError):
        read_weekly_dataset(tmp_path, new.manifest_sha256)
    assert read_weekly_dataset(tmp_path, first.manifest_sha256) == first
    assert write_weekly_dataset(tmp_path, new) == marker
    assert read_weekly_dataset(tmp_path, new.manifest_sha256) == new


def test_four_overlapping_writers_can_share_content_or_an_identical_marker(tmp_path):
    early, final, _ = _stages()
    snapshots = (early, final, final, early)
    start = Barrier(4)

    def publish(stage):
        start.wait(timeout=25)
        return write_weekly_dataset(tmp_path, stage), read_weekly_dataset(
            tmp_path, stage.manifest_sha256
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(publish, snapshots))
    assert results == [(_paths(tmp_path, s)[2], s) for s in snapshots]
    assert set(tmp_path.iterdir()) == set(_paths(tmp_path, early) + _paths(tmp_path, final))


@pytest.mark.parametrize("part", [0, 1, 2], ids=["features", "labels", "manifest"])
@pytest.mark.parametrize("damage", ["same_size_edit", "truncated", "oversized", "missing"])
def test_read_rejects_the_exact_missing_or_corrupt_part_and_never_uses_a_sibling(
    tmp_path, part, damage
):
    prior, _, new = _stages()
    write_weekly_dataset(tmp_path, prior)
    write_weekly_dataset(tmp_path, new)
    path = _paths(tmp_path, new)[part]
    data = path.read_bytes()
    if damage == "same_size_edit":
        path.write_bytes(b"X" + data[1:])
    elif damage == "truncated":
        path.write_bytes(data[:-1])
    elif damage == "oversized":
        # Sparse extension exercises real bounded reads without materializing the fixture in RAM.
        limit = 64 * 1024 if part == 2 else 8 * 1024 * 1024
        with path.open("r+b") as fh:
            fh.truncate(limit + 1)
    else:
        path.unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        read_weekly_dataset(tmp_path, new.manifest_sha256)
    assert read_weekly_dataset(tmp_path, prior.manifest_sha256) == prior


@pytest.mark.parametrize("part", [0, 1, 2])
def test_immutable_publication_refuses_to_repair_or_replace_preexisting_corruption(tmp_path, part):
    prior, _, new = _stages()
    write_weekly_dataset(tmp_path, prior)
    path = _paths(tmp_path, new)[part]
    path.write_bytes(b"not your object to overwrite")
    with pytest.raises(ValueError):
        write_weekly_dataset(tmp_path, new)
    assert path.read_bytes() == b"not your object to overwrite"
    assert read_weekly_dataset(tmp_path, prior.manifest_sha256) == prior


@pytest.mark.parametrize("bad", ["../unused", "A" * 64, "a" * 63, "a" * 64 + "\n", None])
def test_invalid_lookup_pin_is_not_a_filename_and_does_not_fall_back(tmp_path, bad):
    stage = _stages()[0]
    write_weekly_dataset(tmp_path, stage)
    with pytest.raises(ValueError):
        read_weekly_dataset(tmp_path, bad)
    assert set(tmp_path.iterdir()) == set(_paths(tmp_path, stage))


@pytest.mark.parametrize(
    "defect",
    [
        "series",
        "width",
        "schema",
        "scope",
        "calendar",
        "policy",
        "label_cut",
        "feature_name",
        "byte_count",
        "boolean_count",
        "bad_digest",
        "label_count",
        "extra_table",
    ],
)
def test_rehashed_but_invalid_manifest_rejected_before_publication_and_on_read(tmp_path, defect):
    s = _stages()[1]

    def alter(m):
        if defect in {"series", "schema", "scope", "calendar", "policy", "label_cut"}:
            key = {
                "series": "series_id",
                "schema": "schema_version",
                "scope": "scope",
                "calendar": "calendar_version",
                "policy": "policy_version",
                "label_cut": "label_cutoff",
            }[defect]
            m[key] = "different"
        elif defect == "width":
            m["extra"] = "wrong schema width"
        elif defect == "extra_table":
            m["tables"]["unused"] = m["tables"]["labels"]
        else:
            name, field, val = {
                "feature_name": ("features", "file", "unexpected.jsonl"),
                "byte_count": ("features", "bytes", len(s.feature_bytes) + 1),
                "boolean_count": ("features", "rows", True),
                "bad_digest": ("labels", "sha256", "f" * 63),
                "label_count": ("labels", "rows", 4),
            }[defect]
            m["tables"][name][field] = val

    _assert_rejected_in_both_directions(tmp_path, _forge(s, alter_manifest=alter))


@pytest.mark.parametrize("part", ["features", "labels", "manifest"])
@pytest.mark.parametrize("defect", ["invalid_utf8", "duplicate_key", "redundant_space"])
def test_canonical_parser_rejects_malformed_bytes_even_with_recomputed_matching_hashes(
    tmp_path, part, defect
):
    s = _stages()[1]
    raw = {"features": s.feature_bytes, "labels": s.label_bytes, "manifest": s.manifest_bytes}[part]
    if defect == "invalid_utf8":
        raw = b"\xff" + raw[1:]
    elif defect == "redundant_space":
        raw = b"{ " + raw[1:]
    else:
        key = b"scope" if part == "manifest" else b"series_id"
        start = raw.index(b'"' + key + b'":')
        end = raw.index(b'"', start + len(key) + 4) + 1
        # All chosen values are simple unescaped strings; duplicate exactly that key and value.
        raw = raw[:start] + raw[start:end] + b"," + raw[start:]
    if part == "manifest":
        broken = replace(s, manifest_bytes=raw, manifest_sha256=_sha(raw))
    else:
        broken = _forge(s, **{"f" if part == "features" else "label_blob": raw})
    _assert_rejected_in_both_directions(tmp_path, broken)


@pytest.mark.parametrize(
    "defect",
    [
        "not_single_lf",
        "label_reorder",
        "key_series",
        "orphan_friday",
        "duplicate_feature",
        "friday_order",
        "target_missing",
        "wrong_ref",
        "bad_mask",
        "bad_revision",
        "wrong_status",
        "payload_on_unknown",
        "false_sign",
        "exclusion_disagrees",
        "known_from_missing_feature",
    ],
)
def test_structurally_inconsistent_rows_are_not_semantically_published_by_matching_counts(
    tmp_path, defect
):
    s = _build()
    features, labels = list(_decode(s.feature_bytes)), list(_decode(s.label_bytes))
    if defect == "label_reorder":
        labels[0], labels[1] = labels[1], labels[0]
    elif defect == "key_series":
        labels[0]["series_id"] = "unrelated"
    elif defect == "orphan_friday":
        labels[3]["friday"] = "2026-03-20"
    elif defect == "duplicate_feature":
        features[1]["friday"] = features[0]["friday"]
    elif defect == "friday_order":
        features[0], features[1] = features[1], features[0]
        labels[:6] = labels[3:6] + labels[:3]
    elif defect == "target_missing":
        labels.pop(1)
    elif defect == "wrong_ref":
        labels[1]["refs"][0] = "not-the-Friday-close"
    elif defect == "bad_mask":
        features[0]["session_mask"][1] = 1  # Native JSON Boolean, not an equal numeric.
    elif defect == "bad_revision":
        features[0]["friday_close"]["revision"] = True
    elif defect == "wrong_status":
        features[0]["status"] = "UNKNOWN"
    elif defect == "payload_on_unknown":
        labels[3]["up"] = False
    elif defect == "false_sign":
        labels[2]["up"] = False  # Intraday return here is +10%.
    elif defect == "exclusion_disagrees":
        labels[6]["reason"] = "incomplete_feature_week"  # Feature row says target_session_closed.
    elif defect == "known_from_missing_feature":
        labels[3] = dict(labels[0], friday=features[1]["friday"])
    f, label_blob = _lines(features), _lines(labels)
    if defect == "not_single_lf":
        label_blob = label_blob.replace(b"\n", b"\r\n")
    _assert_rejected_in_both_directions(tmp_path, _forge(s, f, label_blob))


def test_invalid_staging_checksum_or_mutable_payload_cannot_create_an_object(tmp_path):
    s = _stages()[0]
    for bad in (
        replace(s, manifest_sha256="0" * 64),
        replace(s, label_bytes=bytearray(s.label_bytes)),
    ):
        with pytest.raises(ValueError):
            write_weekly_dataset(tmp_path, bad)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("withheld", [0, 1, 2], ids=["close", "gap", "intraday"])
def test_complete_triplet_with_just_one_label_withheld_is_not_a_possible_s02_join(
    tmp_path, withheld
):
    s = _stages()[1]
    labels = list(_decode(s.label_bytes))
    labels[withheld].update(
        status="UNKNOWN",
        reason="label_unavailable",
        return_pct=None,
        up=None,
        refs=None,
        known_at=None,
    )
    _assert_rejected_in_both_directions(tmp_path, _forge(s, label_blob=_lines(labels)))


@pytest.mark.parametrize(
    ("target_index", "ref_index"), [(2, 0), (2, 1)], ids=["open-ref", "close-ref"]
)
def test_three_known_outcomes_must_link_the_same_monday_sources_across_targets(
    tmp_path, target_index, ref_index
):
    s = _stages()[1]
    labels = list(_decode(s.label_bytes))
    labels[target_index]["refs"][ref_index] = "different-admitted-receipt"
    _assert_rejected_in_both_directions(tmp_path, _forge(s, label_blob=_lines(labels)))


def test_valid_utf8_newline_like_characters_do_not_split_canonical_jsonl_records(tmp_path):
    series = "fixture-\u2028series"
    ref = 'friday-\u0085-nel-\u2028-line-separator-\u2029-paragraph-the-real\nnewline-"'
    raw = (
        replace(F, ref=ref, series_id=series),
        replace(OPEN_FIX, series_id=series),
        replace(C, series_id=series),
    )
    stage = _build(raw, (A,), MON_CLOSE + LATE, series_id=series)
    assert stage.feature_bytes.count(b"\n") == 1
    assert stage.label_bytes.count(b"\n") == 3
    assert "\u2028".encode() in stage.feature_bytes and "\u0085".encode() in stage.label_bytes
    write_weekly_dataset(tmp_path, stage)
    loaded = read_weekly_dataset(tmp_path, stage.manifest_sha256)
    assert loaded == stage
    assert _decode(loaded.feature_bytes)[0]["friday_close"]["ref"] == ref


def test_error_reported_after_the_final_link_does_not_undo_an_already_visible_snapshot(
    tmp_path, monkeypatch
):
    prior, _, new = _stages()
    write_weekly_dataset(tmp_path, prior)
    marker = _paths(tmp_path, new)[2]
    link = os.link

    def error_after_success(src, dst, *args, **kwargs):
        result = link(src, dst, *args, **kwargs)
        if Path(dst) == marker:
            assert read_weekly_dataset(tmp_path, new.manifest_sha256) == new
            raise OSError("injected after marker publication succeeded")
        return result

    with monkeypatch.context() as guard:
        guard.setattr(os, "link", error_after_success)
        with pytest.raises(OSError, match="after marker publication"):
            write_weekly_dataset(tmp_path, new)
    assert read_weekly_dataset(tmp_path, new.manifest_sha256) == new
    assert read_weekly_dataset(tmp_path, prior.manifest_sha256) == prior
    assert write_weekly_dataset(tmp_path, new) == marker
    assert set(tmp_path.iterdir()) == set(_paths(tmp_path, prior) + _paths(tmp_path, new))


def test_second_file_flush_failure_cleans_own_staging_and_leaves_existing_snapshot(
    tmp_path, monkeypatch
):
    prior, _, new = _stages()
    write_weekly_dataset(tmp_path, prior)
    sentinel = tmp_path / "foreign.tmp"
    sentinel.write_bytes(b"preserve")
    fsync = os.fsync
    calls = 0

    def fail_on_second(fd):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("fixture second fsync failure")
        fsync(fd)

    with monkeypatch.context() as guard:
        guard.setattr(os, "fsync", fail_on_second)
        with pytest.raises(OSError, match="second fsync"):
            write_weekly_dataset(tmp_path, new)
    assert calls == 2
    with pytest.raises(FileNotFoundError):
        read_weekly_dataset(tmp_path, new.manifest_sha256)
    assert read_weekly_dataset(tmp_path, prior.manifest_sha256) == prior
    assert set(tmp_path.iterdir()) <= {sentinel, *_paths(tmp_path, prior), _paths(tmp_path, new)[0]}
    assert sentinel.read_bytes() == b"preserve"
    write_weekly_dataset(tmp_path, new)
    assert read_weekly_dataset(tmp_path, new.manifest_sha256) == new


@pytest.mark.parametrize("target", [0, 1, 2], ids=["close-only", "gap-only", "intraday-only"])
def test_known_label_cannot_predate_the_target_monday_in_new_york_even_if_utc_says_monday(
    tmp_path, target
):
    raw = ((F, C), (F, OPEN_FIX), (OPEN_FIX, C))[target]
    stamp = MON_CLOSE + LATE
    stage = _build(raw, (A,), stamp)
    labels = list(_decode(stage.label_bytes))
    assert [i for i, row in enumerate(labels) if row["status"] == "KNOWN"] == [target]
    # 02:30Z Monday is 22:30 on the preceding New York Sunday (EDT).
    labels[target]["known_at"] = "2026-03-09T02:30:00Z"
    _assert_rejected_in_both_directions(tmp_path, _forge(stage, label_blob=_lines(labels)))


@pytest.mark.parametrize("wrong", ["2026-03-09T20:00:02Z", "2026-03-09T20:00:04Z"])
def test_known_intraday_receipt_is_the_later_of_close_and_gap_even_if_open_arrives_last(
    tmp_path, wrong
):
    from datetime import timedelta

    late_open = replace(OPEN_FIX, available_at=MON_CLOSE + timedelta(seconds=3))
    stage = _build((F, late_open, C), (A,), MON_CLOSE + timedelta(seconds=5))
    labels = list(_decode(stage.label_bytes))
    assert [r["known_at"] for r in labels] == [
        "2026-03-09T20:00:02Z",
        "2026-03-09T20:00:03Z",
        "2026-03-09T20:00:03Z",
    ]
    # Separate roots: the valid object itself must persist, while a fully rehashed
    # join with an intra receipt either earlier OR later than max(CLOSE,GAP) cannot.
    good = tmp_path / "valid"
    bad = tmp_path / "altered"
    good.mkdir()
    bad.mkdir()
    write_weekly_dataset(good, stage)
    assert read_weekly_dataset(good, stage.manifest_sha256) == stage
    labels[2]["known_at"] = wrong
    _assert_rejected_in_both_directions(bad, _forge(stage, label_blob=_lines(labels)))


@pytest.mark.parametrize("source_price", ["1E+128", "1E-128"])
def test_canonical_fixed_point_output_can_be_wider_than_its_raw_decimal_input(
    tmp_path, source_price
):
    from decimal import Decimal

    stage = _build((replace(F, price=Decimal(source_price)),), (A,), MON_OPEN)
    parsed = _decode(stage.feature_bytes)[0]["friday_close"]["price"]
    assert len(parsed) > 128 and Decimal(parsed) == Decimal(source_price)
    write_weekly_dataset(tmp_path, stage)
    assert read_weekly_dataset(tmp_path, stage.manifest_sha256) == stage
