"""Offline, two-table weekly staging: independent byte and point-in-time witnesses."""

import json
from dataclasses import FrozenInstanceError, fields, replace
from datetime import timedelta, timezone
from decimal import Decimal, localcontext
from hashlib import sha256

import pytest
from test_phase4_weekly_correlation import US, _t
from test_phase4_weekly_research import FRI, LATE, MON_CLOSE, MON_OPEN, OPEN_FIX, SERIES, C, F, fix

from autoaxe.domain.weekly_dataset import (
    WeeklyDatasetStaging,
    materialize_weekly_dataset,
    verify_weekly_dataset_staging,
)
from autoaxe.domain.weekly_fold import WeeklyAnchor

TARGETS = ("MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY")
A = WeeklyAnchor(FRI.date(), FRI)
F1 = _t("2026-03-13", "20:00")
A1 = WeeklyAnchor(F1.date(), F1)
O1 = fix("only-monday-open", _t("2026-03-16", "13:30"), "100")
C1 = fix("only-monday-close", _t("2026-03-16", "20:00"), "105")
EXCLUDED = (
    ("2026-04-03", "20:00", "target_session_closed", [True, True, True, True, False]),
    ("2026-09-04", "20:00", "target_session_closed", [True] * 5),
    ("2026-11-27", "18:00", "incomplete_feature_week", [True, True, True, False, True]),
)
HOLIDAYS = tuple(WeeklyAnchor(_t(day, hour).date(), _t(day, hour)) for day, hour, _, _ in EXCLUDED)
CUT = _t("2026-12-01", "00:00")
ALL = (A, A1, *HOLIDAYS)
RAW = (F, OPEN_FIX, C, O1, C1)
FEATURE_FIELDS = {
    "series_id",
    "friday",
    "friday_cutoff",
    "session_mask",
    "status",
    "reason",
    "friday_close",
}
LABEL_FIELDS = {
    "series_id",
    "friday",
    "target_id",
    "status",
    "reason",
    "return_pct",
    "up",
    "refs",
    "known_at",
}


def _build(rows=RAW, anchors=ALL, cutoff=CUT, series_id=SERIES):
    return materialize_weekly_dataset(
        series_id=series_id, anchors=anchors, label_cutoff=cutoff, rows=rows
    )


def _verify(expected, trusted, rows=RAW, anchors=ALL, cutoff=CUT, series_id=SERIES):
    return verify_weekly_dataset_staging(
        expected=expected,
        trusted_manifest_sha256=trusted,
        series_id=series_id,
        anchors=anchors,
        label_cutoff=cutoff,
        rows=rows,
    )


def _decode(payload):
    return tuple(json.loads(row) for row in payload.splitlines())


def _json(obj):
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _sha(payload):
    return sha256(payload).hexdigest()


def _desc(file, payload):
    return dict(file=file, rows=payload.count(b"\n"), bytes=len(payload), sha256=_sha(payload))


def _payload(row):
    return row["return_pct"], row["up"], row["refs"], row["known_at"]


def _known(rows):
    return {row["target_id"]: _payload(row) for row in rows if row["status"] == "KNOWN"}


def test_multiweek_row_identity_holiday_categories_and_full_expected_manifest():
    stage = _build()
    feature, label = _decode(stage.feature_bytes), _decode(stage.label_bytes)
    assert (len(feature), len(label)) == (5, 15)
    assert all(set(row) == FEATURE_FIELDS and row["series_id"] == SERIES for row in feature)
    assert all(set(row) == LABEL_FIELDS and row["series_id"] == SERIES for row in label)
    assert [row["friday"] for row in feature] == [a.friday.isoformat() for a in ALL]
    assert [(row["friday"], row["target_id"]) for row in label] == [
        (a.friday.isoformat(), target) for a in ALL for target in TARGETS
    ]
    assert feature[0] == {
        "series_id": SERIES,
        "friday": "2026-03-06",
        "friday_cutoff": "2026-03-06T21:00:00Z",
        "session_mask": [True] * 5,
        "status": "AVAILABLE",
        "reason": None,
        "friday_close": {
            "series_id": SERIES,
            "ref": F.ref,
            "revision": 1,
            "event_at": "2026-03-06T21:00:00Z",
            "available_at": "2026-03-06T21:00:00Z",
            "ingested_at": "2026-03-06T21:00:00Z",
            "price": "100",
            "currency": "USD",
            "adjustment": "split",
            "generation": "v1",
            "final": True,
        },
    }
    assert (feature[1]["status"], feature[1]["reason"], feature[1]["friday_close"]) == (
        "UNKNOWN",
        "friday_close_unavailable",
        None,
    )
    assert _known(label[:3]) == {
        "MONDAY_CLOSE": ("-12", False, [F.ref, C.ref], "2026-03-09T20:00:02Z"),
        "MONDAY_GAP": ("-20", False, [F.ref, OPEN_FIX.ref], "2026-03-09T13:30:00Z"),
        "MONDAY_INTRADAY": ("10", True, [OPEN_FIX.ref, C.ref], "2026-03-09T20:00:02Z"),
    }
    assert _known(label[3:6]) == {
        "MONDAY_INTRADAY": ("5", True, [O1.ref, C1.ref], "2026-03-16T20:00:00Z")
    }
    assert all(
        (r["status"], r["reason"], _payload(r)) == ("UNKNOWN", "label_unavailable", (None,) * 4)
        for r in label[3:5]
    )
    assert all(r["reason"] is None for r in (*label[:3], label[5]))
    for i, (_, _, reason, mask) in enumerate(EXCLUDED, 2):
        r = feature[i]
        assert (r["status"], r["reason"], r["session_mask"], r["friday_close"]) == (
            "EXCLUDED",
            reason,
            mask,
            None,
        )
        # No rolling to a neighboring open date or zero-filling a holiday.
        assert all(
            (r["status"], r["reason"], _payload(r)) == ("EXCLUDED", reason, (None,) * 4)
            for r in label[3 * i : 3 * i + 3]
        )
    want = {
        "schema_version": "weekly-dataset-staging-v1",
        "scope": "synthetic_offline",
        "series_id": SERIES,
        "calendar_version": "xnys_regular_2024_2028_reviewed_20261129",
        "policy_version": "friday-anchor-independent-monday-labels-v1",
        "label_cutoff": "2026-12-01T00:00:00Z",
        "tables": {
            "features": _desc("features.jsonl", stage.feature_bytes),
            "labels": _desc("labels.jsonl", stage.label_bytes),
        },
    }
    assert stage.manifest_bytes == _json(want)
    assert stage.manifest_sha256 == _sha(stage.manifest_bytes)
    for relation, decoded in ((stage.feature_bytes, feature), (stage.label_bytes, label)):
        assert relation == b"".join(_json(row) + b"\n" for row in decoded)
        assert b"\r" not in relation


def test_zero_anchors_and_zero_raw_are_different_and_have_well_defined_bytes():
    empty = _build(anchors=(), rows=())
    assert empty.feature_bytes == empty.label_bytes == b""
    m = json.loads(empty.manifest_bytes)
    assert m["tables"] == {
        "features": _desc("features.jsonl", b""),
        "labels": _desc("labels.jsonl", b""),
    }
    assert empty.manifest_sha256 == _sha(empty.manifest_bytes)
    missing = _build(anchors=(A,), rows=())
    (feature,) = _decode(missing.feature_bytes)
    labels = _decode(missing.label_bytes)
    assert (feature["status"], feature["friday_close"]) == ("UNKNOWN", None)
    assert tuple(r["target_id"] for r in labels) == TARGETS
    assert all(r["status"] == "UNKNOWN" and _payload(r) == (None,) * 4 for r in labels)


@pytest.mark.parametrize("clock", ["available_at", "ingested_at"])
def test_inclusive_exact_maturity_and_later_correction_change_labels_not_friday(clock):
    close = replace(C, ingested_at=MON_CLOSE)
    first_cut = MON_CLOSE + LATE
    close = replace(close, **{clock: first_cut})
    correction_cut = first_cut + timedelta(seconds=3)
    correction = replace(
        close, revision=2, ref="corrected-monday", price=Decimal("100"), **{clock: correction_cut}
    )
    friday_late = replace(
        F, ref="late-friday", revision=9, price=Decimal("10"), **{clock: FRI + US}
    )
    data = (correction, close, friday_late, F, OPEN_FIX)
    views = [
        _build(data, (A,), cut)
        for cut in (
            MON_OPEN - US,
            MON_OPEN,
            first_cut - US,
            first_cut,
            correction_cut - US,
            correction_cut,
        )
    ]
    assert len({view.feature_bytes for view in views}) == 1
    assert len({view.manifest_bytes for view in views}) == len(views)
    assert not any(
        s.encode() in views[-1].feature_bytes
        for s in (
            "corrected-monday",
            "monday-open",
            "monday-close",
            "late-friday",
            "label_cutoff",
            "known_at",
            "2026-03-09",
        )
    )
    known = [_known(_decode(s.label_bytes)) for s in views]
    assert not known[0]
    assert set(known[1]) == {"MONDAY_GAP"} and known[1] == known[2]
    assert known[3]["MONDAY_CLOSE"] == ("-12", False, [F.ref, C.ref], "2026-03-09T20:00:02Z")
    assert known[3] == known[4]
    assert known[5] == {
        "MONDAY_GAP": known[3]["MONDAY_GAP"],
        "MONDAY_CLOSE": ("0", False, [F.ref, correction.ref], "2026-03-09T20:00:05Z"),
        "MONDAY_INTRADAY": ("25", True, [OPEN_FIX.ref, correction.ref], "2026-03-09T20:00:05Z"),
    }
    no_monday = _build((F,), (A,), correction_cut)
    assert no_monday.feature_bytes == views[-1].feature_bytes
    assert not _known(_decode(no_monday.label_bytes))


@pytest.mark.parametrize("kind", ["newer_nonfinal", "foreign_generation", "different_series"])
def test_lacking_a_pinned_or_compatible_price_does_not_forge_an_outcome(kind):
    if kind == "newer_nonfinal":
        data = (F, OPEN_FIX, C, replace(C, revision=2, final=False, ref="provisional"))
    elif kind == "foreign_generation":
        data = (F, OPEN_FIX, replace(C, generation="other", ref="other-basis"))
    else:
        data = (F, OPEN_FIX, replace(C, series_id="other", ref="other-series"))
    stage = _build(data, (A,))
    assert stage.feature_bytes == _build((F,), (A,)).feature_bytes
    close, gap, day = _decode(stage.label_bytes)
    assert _payload(gap) == ("-20", False, [F.ref, OPEN_FIX.ref], "2026-03-09T13:30:00Z")
    assert all(
        (r["status"], r["reason"], _payload(r)) == ("UNKNOWN", "label_unavailable", (None,) * 4)
        for r in (close, day)
    )


def test_equivalent_offsets_decimal_spellings_reordering_and_identical_duplicates_are_byte_stable():
    offset = timezone(timedelta(hours=9))
    ref = 'Friday-\u03b1-\u91d1\nquoted"'
    f = replace(F, ref=ref, price=Decimal("100.000"))
    raw = (f, OPEN_FIX, C, O1, C1)
    control = _build(raw)
    twins = tuple(
        replace(
            r,
            event_at=r.event_at.astimezone(offset),
            available_at=r.available_at.astimezone(offset),
            ingested_at=r.ingested_at.astimezone(offset),
        )
        for r in raw
    )
    with localcontext() as ambient:
        ambient.prec = 3
        reread = _build(
            (*twins[::-1], twins[1], replace(f, price=Decimal("1E+2"))),
            ALL[::-1],
            CUT.astimezone(offset),
        )
    assert control == reread
    assert ref.encode("utf-8").split(b"\n")[0] in control.feature_bytes
    assert _decode(control.feature_bytes)[0]["friday_close"]["ref"] == ref
    assert control.feature_bytes.count(b"\n") == 5
    assert control.label_bytes.count(b"\n") == 15


def test_a_changed_selected_friday_changes_its_row_and_only_the_referencing_targets():
    later = replace(F, revision=2, ref="friday-revised", price=Decimal("200"))
    orig = _build((F, OPEN_FIX, C), (A,))
    new = _build((F, OPEN_FIX, later, C), (A,))
    assert new.feature_bytes != orig.feature_bytes and new.manifest_sha256 != orig.manifest_sha256
    assert _decode(new.feature_bytes)[0]["friday_close"]["revision"] == 2
    old_labels = _decode(orig.label_bytes)
    new_labels = _decode(new.label_bytes)
    assert _payload(new_labels[0]) == ("-56", False, [later.ref, C.ref], "2026-03-09T20:00:02Z")
    assert _payload(new_labels[1]) == (
        "-60",
        False,
        [later.ref, OPEN_FIX.ref],
        "2026-03-09T13:30:00Z",
    )
    assert new_labels[2] == old_labels[2]


@pytest.mark.parametrize(
    "bad",
    [
        "different_cut_same_friday",
        "duplicate",
        "before_last_anchor",
        "naive",
        "empty_series",
        "conflicting_visible_revision",
    ],
)
def test_invalid_anchor_or_cutoff_and_selected_conflicts_are_rejected(bad):
    with pytest.raises(ValueError):
        if bad == "different_cut_same_friday":
            _build(anchors=(A, WeeklyAnchor(A.friday, FRI + US)))
        elif bad == "duplicate":
            _build(anchors=(A, A))
        elif bad == "before_last_anchor":
            _build(cutoff=ALL[-1].cutoff - US)
        elif bad == "naive":
            _build(cutoff=CUT.replace(tzinfo=None))
        elif bad == "empty_series":
            _build(series_id="")
        else:
            _build((F, OPEN_FIX, C, replace(C, ref="different")), (A,))


def test_physical_input_and_encoded_table_limits_are_not_silent_truncation():
    # Even byte-identical copies count toward the stated raw ingest cap.
    once = _build((F,), (A,))
    assert _build((F,) * 8192, (A,)) == once
    with pytest.raises(ValueError):
        _build((F,) * 8193, (A,))
    with pytest.raises(ValueError):
        _build((replace(F, ref="r" * (8 * 1024 * 1024)),), (A,))
    # Feature side remains tiny, so this one exceeds the independent label side.
    with pytest.raises(ValueError):
        _build((F, replace(OPEN_FIX, ref="r" * (8 * 1024 * 1024)), C), (A,))


def test_roundtrip_bytes_in_a_fresh_directory_verify_with_separately_retained_manifest_pin(
    tmp_path,
):
    stage = _build()
    files = {
        "features.jsonl": stage.feature_bytes,
        "labels.jsonl": stage.label_bytes,
        "manifest.json": stage.manifest_bytes,
    }
    for filename, payload in files.items():
        (tmp_path / filename).write_bytes(payload)
    read = {name: (tmp_path / name).read_bytes() for name in files}
    reconstructed = WeeklyDatasetStaging(
        read["features.jsonl"],
        read["labels.jsonl"],
        read["manifest.json"],
        _sha(read["manifest.json"]),
    )
    assert tuple(f.name for f in fields(reconstructed)) == (
        "feature_bytes",
        "label_bytes",
        "manifest_bytes",
        "manifest_sha256",
    )
    assert _verify(reconstructed, stage.manifest_sha256) == stage
    with pytest.raises(FrozenInstanceError):
        reconstructed.manifest_sha256 = "0" * 64


@pytest.mark.parametrize(
    "change",
    [
        "whitespace",
        "wrong_pin",
        "manifest_digest",
        "alter_manifest",
        "orphan_label",
        "removed_feature",
    ],
)
def test_verifier_matches_original_raw_evidence_not_just_self_consistent_digests(change):
    stage = _build()
    pin = stage.manifest_sha256
    expected = stage
    if change == "whitespace":
        expected = replace(stage, label_bytes=stage.label_bytes + b"\n")
    elif change == "wrong_pin":
        pin = "0" * 64
    elif change == "manifest_digest":
        expected = replace(stage, manifest_sha256="0" * 64)
    elif change == "alter_manifest":
        expected = replace(stage, manifest_bytes=stage.manifest_bytes + b"\n")
    else:
        manifest = json.loads(stage.manifest_bytes)
        if change == "orphan_label":
            orphan = dict(_decode(stage.label_bytes)[0], friday="2025-12-26")
            changed = stage.label_bytes + _json(orphan) + b"\n"
            manifest["tables"]["labels"] = _desc("labels.jsonl", changed)
            expected = replace(stage, label_bytes=changed)
        else:
            changed = b"".join(line + b"\n" for line in stage.feature_bytes.splitlines()[1:])
            manifest["tables"]["features"] = _desc("features.jsonl", changed)
            expected = replace(stage, feature_bytes=changed)
        manifest_bytes = _json(manifest)
        pin = _sha(manifest_bytes)
        expected = replace(expected, manifest_bytes=manifest_bytes, manifest_sha256=pin)
    with pytest.raises(ValueError):
        _verify(expected, pin)


@pytest.mark.parametrize("different", ["source_ref", "series", "anchor_cut", "label_cut"])
def test_authentic_object_is_not_interchangeable_between_input_snapshots(different):
    stage = _build()
    changed = {}
    if different == "source_ref":
        changed["rows"] = (F, OPEN_FIX, replace(C, ref="other-receipt"), O1, C1)
    elif different == "series":
        changed["series_id"] = "other-series"
    elif different == "anchor_cut":
        changed["anchors"] = (WeeklyAnchor(A.friday, FRI + US), *ALL[1:])
    else:
        changed["cutoff"] = CUT + US
    with pytest.raises(ValueError):
        _verify(stage, stage.manifest_sha256, **changed)


@pytest.mark.parametrize("series_id", [" ", "a" * 257, "\ud800"])
def test_even_an_empty_snapshot_requires_a_bounded_encodable_series_pin(series_id):
    with pytest.raises(ValueError):
        _build((), (), series_id=series_id)
    valid = "\u91d1" * 256
    assert json.loads(_build((), (), series_id=valid).manifest_bytes)["series_id"] == valid


@pytest.mark.parametrize(
    ("part", "field", "value"), [(F, "revision", True), (OPEN_FIX, "final", 1), (C, "ref", 19)]
)
def test_visible_selected_schema_must_not_silently_coerce_revision_final_or_link_ref(
    part, field, value
):
    altered = replace(part, **{field: value})
    rows = tuple(altered if row == part else row for row in (F, OPEN_FIX, C))
    with pytest.raises(ValueError):
        _build(rows, (A,))
    bad_later = replace(altered, ingested_at=CUT + US)
    reference = _build((F, OPEN_FIX, C), (A,))
    assert _build((F, OPEN_FIX, C, bad_later), (A,)) == reference
    good = replace(part, revision=2)
    assert _build((*rows, good), (A,)) == _build(
        tuple(good if row == part else row for row in (F, OPEN_FIX, C)), (A,)
    )


@pytest.mark.parametrize("field", ["feature_bytes", "label_bytes", "manifest_bytes"])
def test_mutable_byte_equal_receipts_are_not_admitted_in_place_of_native_bytes(field):
    stage = _build()
    with pytest.raises(ValueError):
        _verify(replace(stage, **{field: bytearray(getattr(stage, field))}), stage.manifest_sha256)


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("ambiguous_copy", ["boolean_revision", "overlong_equal_price"])
def test_selected_equal_comparing_duplicates_cannot_choose_a_different_validation_by_tape_order(
    flip, ambiguous_copy
):
    alternate = (
        replace(F, revision=True)
        if ambiguous_copy == "boolean_revision"
        else replace(F, price=Decimal("100." + "0" * 140))
    )
    assert F == alternate  # Python equality alone is not the declared export schema.
    twins = (alternate, F) if flip else (F, alternate)
    with pytest.raises(ValueError):
        _build((*twins, OPEN_FIX, C), (A,))


@pytest.mark.parametrize("reverse_clocks", [False, True])
@pytest.mark.parametrize("has_previous_close", [False, True])
def test_fall_back_distinct_real_clock_instants_never_release_new_monday_labels_early(
    reverse_clocks, has_previous_close
):
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from autoaxe.domain.weekly_research import weekly_labels

    friday, monday_open, monday_close = (
        _t("2026-10-23", "20:00"),
        _t("2026-10-26", "13:30"),
        _t("2026-10-26", "20:00"),
    )
    anchor = WeeklyAnchor(friday.date(), friday)
    f = fix("fall-friday", friday, "100")
    o = fix("fall-monday-open", monday_open, "80")
    old = fix("fall-monday-v1", monday_close, "88")
    ny = ZoneInfo("America/New_York")
    early = datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    late = early.replace(fold=1)
    at_release = _t("2026-11-01", "06:30")
    assert (early.astimezone(UTC), late.astimezone(UTC)) == (_t("2026-11-01", "05:30"), at_release)
    available, ingested = (late, early) if reverse_clocks else (early, late)
    new = replace(
        old,
        ref="fall-monday-v2",
        price=Decimal(100),
        revision=2,
        available_at=available,
        ingested_at=ingested,
    )
    utc_new = replace(
        new, available_at=available.astimezone(UTC), ingested_at=ingested.astimezone(UTC)
    )
    prefix = (f, o, old) if has_previous_close else (f, o)
    raw = (*prefix, new)
    utc_raw = (*prefix, utc_new)
    for cut in (_t("2026-11-01", "06:00"), at_release - US, at_release):
        stage = _build(raw, (anchor,), cut)
        # The same two moments must not depend on spelling as UTC vs New York.
        assert stage == _build(utc_raw, (anchor,), cut)
        s02 = weekly_labels(anchor.friday, SERIES, anchor.cutoff, cut, raw)
        assert s02 == weekly_labels(anchor.friday, SERIES, anchor.cutoff, cut, utc_raw)
        known = _known(_decode(stage.label_bytes))
        close_dependent = set(known) - {"MONDAY_GAP"}
        assert known["MONDAY_GAP"][:3] == ("-20", False, [f.ref, o.ref])
        if cut < at_release and not has_previous_close:
            assert close_dependent == set()
            assert tuple(label.target_id for label in s02.labels) == ("MONDAY_GAP",)
            continue
        assert close_dependent == {"MONDAY_CLOSE", "MONDAY_INTRADAY"}
        if cut == at_release:
            ref, last, close_pct, day_pct = new.ref, at_release, "0", "25"
        else:
            ref, last, close_pct, day_pct = old.ref, monday_close, "-12", "10"
        stamp = last.isoformat().replace("+00:00", "Z")
        assert known["MONDAY_CLOSE"] == (close_pct, False, [f.ref, ref], stamp)
        assert known["MONDAY_INTRADAY"] == (day_pct, True, [o.ref, ref], stamp)
        for label in s02.labels:
            if label.target_id != "MONDAY_GAP":
                assert label.known_at.astimezone(UTC) == last
                assert label.refs[-1] == ref


@pytest.mark.parametrize("reverse_rows", [False, True])
def test_same_revision_receipt_distinct_only_by_fold_conflicts_once_both_instants_are_visible(
    reverse_rows,
):
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from autoaxe.domain.weekly_research import weekly_labels

    early = datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/New_York"))
    late = early.replace(fold=1)
    f = fix("oct-friday", _t("2026-10-23", "20:00"), "100")
    o = fix("oct-open", _t("2026-10-26", "13:30"), "80")
    c = fix("same-ref", _t("2026-10-26", "20:00"), "88")
    first, second = replace(c, ingested_at=early), replace(c, ingested_at=late)
    anchor = WeeklyAnchor(f.event_at.date(), f.event_at)
    pair = (second, first) if reverse_rows else (first, second)
    raw = (f, o, *pair)
    middle, exact = _t("2026-11-01", "06:00"), _t("2026-11-01", "06:30")
    got = _known(_decode(_build(raw, (anchor,), middle).label_bytes))
    assert got["MONDAY_CLOSE"][-1] == "2026-11-01T05:30:00Z"
    assert got["MONDAY_INTRADAY"][-1] == "2026-11-01T05:30:00Z"
    with pytest.raises(ValueError):
        _build(raw, (anchor,), exact)
    with pytest.raises(ValueError):
        weekly_labels(anchor.friday, SERIES, anchor.cutoff, exact, raw)
    # Re-spelling the very same moment in UTC remains an identical duplicate.
    alias = replace(first, ingested_at=early.astimezone(UTC))
    assert _build((f, o, first, alias), (anchor,), exact) == _build((f, o, first), (anchor,), exact)
