"""Calendar coverage against real pinned local artifacts, never a market-data sample."""

from dataclasses import FrozenInstanceError, fields, replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from test_phase4_weekly_correlation import US, _t
from test_phase4_weekly_dataset import A1, C1, O1, A, _build, _decode
from test_phase4_weekly_dataset_store import _forge, _lines, _paths
from test_phase4_weekly_research import LATE, MON_CLOSE, MON_OPEN, OPEN_FIX, SERIES, C, F, fix

from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.infrastructure.weekly_dataset_store import read_weekly_dataset, write_weekly_dataset
from autoaxe.infrastructure.weekly_history_coverage import read_weekly_history_coverage

ABSENT = ("ABSENT",) * 3
UNKNOWN = ("UNKNOWN",) * 3
EXCLUDED = ("EXCLUDED",) * 3
KNOWN = ("KNOWN",) * 3


def _anchor(day, hour):
    at = _t(day, hour)
    return WeeklyAnchor(at.date(), at)


def _report(root, stage, **kwargs):
    write_weekly_dataset(root, stage)
    return read_weekly_history_coverage(root, stage.manifest_sha256, **kwargs)


def _on(report, friday):
    day = date.fromisoformat(friday)
    return next(w for w in report.weeks if w.friday == day)


def _check_counts(r):
    assert r.eligible_due_count == sum(w.calendar_status == "ELIGIBLE" for w in r.weeks)
    assert r.missing_due_count == sum(
        w.calendar_status == "ELIGIBLE" and w.feature_status == "ABSENT" for w in r.weeks
    )
    assert r.available_feature_count == sum(w.feature_status == "AVAILABLE" for w in r.weeks)
    assert r.known_label_counts == tuple(
        sum(w.label_statuses[i] == "KNOWN" for w in r.weeks) for i in range(3)
    )
    assert tuple(w.friday for w in r.weeks) == tuple(sorted({w.friday for w in r.weeks}))


@pytest.mark.parametrize("physical", [False, True], ids=["empty-snapshot", "partial-evidence"])
def test_2024_january_hand_counted_support_separates_unreviewed_absent_excluded_and_available(
    tmp_path, physical
):
    # Feb 1st in UTC, still Jan 31st in New York. Only four Fridays lie in 2024.
    cut = _t("2024-02-01", "04:59")
    jan5, jan19, jan26 = (_anchor("2024-01-" + n, "21:00") for n in ("05", "19", "26"))
    raw = (
        fix("jan-f", jan26.cutoff, "100"),
        fix("jan-o", _t("2024-01-29", "14:30"), "80"),
        fix("jan-c", _t("2024-01-29", "21:00"), "88"),
    )
    stage = _build(raw if physical else (), (jan5, jan19, jan26) if physical else (), cut)
    report = _report(tmp_path, stage)
    assert report == read_weekly_history_coverage(tmp_path, stage.manifest_sha256, years=3)
    assert (report.series_id, report.manifest_sha256, report.years, report.label_cutoff) == (
        SERIES,
        stage.manifest_sha256,
        3,
        cut,
    )
    assert (report.start_exclusive, report.end_inclusive) == (date(2021, 1, 31), date(2024, 1, 31))
    assert len(report.weeks) == 156
    assert (report.weeks[0].friday, report.weeks[-1].friday) == (
        date(2021, 2, 5),
        date(2024, 1, 26),
    )
    assert all(
        (
            w.calendar_status,
            w.calendar_reason,
            w.friday_close_at,
            w.feature_status,
            w.label_statuses,
        )
        == ("UNREVIEWED", "calendar_out_of_range", None, "ABSENT", ABSENT)
        for w in report.weeks[:-4]
    )
    # Jan 5 had no New Year's Monday. Jan 12's NEXT Monday is MLK Day.
    # Jan 19 has that same closed Monday in its feature week. Jan 26 is due.
    reasons = ("incomplete_feature_week", "target_session_closed", "incomplete_feature_week", None)
    for i, w in enumerate(report.weeks[-4:]):
        assert (w.calendar_status, w.calendar_reason) == (
            ("EXCLUDED" if i < 3 else "ELIGIBLE"),
            reasons[i],
        )
        assert w.friday_close_at == _t(w.friday.isoformat(), "21:00")
        stored = physical and i != 1
        assert w.feature_status == (
            "ABSENT" if not stored else "EXCLUDED" if i < 3 else "AVAILABLE"
        )
        assert w.label_statuses == (ABSENT if not stored else EXCLUDED if i < 3 else KNOWN)
    assert (report.eligible_due_count, report.missing_due_count) == (1, 0 if physical else 1)
    assert (report.available_feature_count, report.known_label_counts) == (
        int(physical),
        (int(physical),) * 3,
    )
    _check_counts(report)


@pytest.mark.parametrize(
    ("years", "start", "first", "weeks", "contains_old"),
    [
        (3, "2025-02-28", "2025-03-07", 156, False),
        (5, "2023-02-28", "2023-03-03", 261, True),
        (10, "2018-02-28", "2018-03-02", 522, True),
    ],
)
def test_leap_day_uses_calendar_anniversary_start_exclusive_and_true_available_records(
    tmp_path, years, start, first, weeks, contains_old
):
    anchor = _anchor("2025-02-28", "21:00")
    stage = _build(
        (fix("old-feature", anchor.cutoff, "123"),), (anchor,), _t("2028-02-29", "23:00")
    )
    r = _report(tmp_path, stage, years=years)
    assert (r.start_exclusive, r.end_inclusive) == (date.fromisoformat(start), date(2028, 2, 29))
    assert len(r.weeks) == weeks
    assert (r.weeks[0].friday, r.weeks[-1].friday) == (date.fromisoformat(first), date(2028, 2, 25))
    assert all(
        x.friday + timedelta(days=7) == y.friday for x, y in zip(r.weeks, r.weeks[1:], strict=False)
    )
    assert any(w.friday == anchor.friday for w in r.weeks) is contains_old
    assert (r.available_feature_count, r.known_label_counts) == (int(contains_old), (0, 0, 0))
    _check_counts(r)


@pytest.mark.parametrize("years", [0, 1, 2, 4, 6, 11, True, 3.0, Decimal(3), "3", None])
def test_lookback_is_a_strict_approved_integer_choice(tmp_path, years):
    stage = _build((), ())
    write_weekly_dataset(tmp_path, stage)
    with pytest.raises(ValueError):
        read_weekly_history_coverage(tmp_path, stage.manifest_sha256, years=years)


def test_target_evidence_stays_separate_from_absent_due_and_known_friday(tmp_path):
    # Mar 6 all known; Mar 13 Friday absent on disk as a value (NOT an absent
    # row), but INTRADAY known; Mar 20 has a Friday but no Monday prices.
    third = _anchor("2026-03-20", "20:00")
    raw = (F, OPEN_FIX, C, O1, C1, fix("mar20", third.cutoff, "50"))
    cut = _t("2026-03-27", "20:00")
    stage = _build(raw, (A, A1, third), cut)
    report = _report(tmp_path, stage)
    for day, feature, targets in (
        ("2026-03-06", "AVAILABLE", KNOWN),
        ("2026-03-13", "UNKNOWN", ("UNKNOWN", "UNKNOWN", "KNOWN")),
        ("2026-03-20", "AVAILABLE", UNKNOWN),
        ("2026-03-27", "ABSENT", ABSENT),
    ):
        w = _on(report, day)
        assert (w.calendar_status, w.feature_status, w.label_statuses) == (
            "ELIGIBLE",
            feature,
            targets,
        )
    assert report.missing_due_count == report.eligible_due_count - 3
    assert (report.available_feature_count, report.known_label_counts) == (2, (1, 1, 2))
    _check_counts(report)


def test_report_ends_on_ny_local_date_not_the_utc_date(tmp_path):
    before = _report(tmp_path, _build((), (), _t("2026-03-13", "03:59:59.999999")))
    at = _report(tmp_path, _build((), (), _t("2026-03-13", "04:00")))
    assert (before.end_inclusive, before.weeks[-1].friday) == (date(2026, 3, 12), date(2026, 3, 6))
    assert (at.end_inclusive, at.weeks[-1].friday) == (date(2026, 3, 13), date(2026, 3, 13))
    assert (at.weeks[-1].calendar_status, at.weeks[-1].label_statuses) == ("NOT_YET_CLOSED", ABSENT)


@pytest.mark.parametrize(
    ("friday", "opening", "closing"),
    [
        ("2026-03-06", "14:30", "21:00"),
        ("2026-03-13", "13:30", "20:00"),
    ],
)
def test_open_is_not_a_due_friday_and_only_the_reviewed_close_instant_starts_it(
    tmp_path, friday, opening, closing
):
    close, open_at = _t(friday, closing), _t(friday, opening)
    for cut, due in (
        (open_at - US, False),
        (open_at, False),
        (close - US, False),
        (close, True),
        (close + US, True),
    ):
        r = _report(tmp_path, _build((), (), cut))
        w = _on(r, friday)
        assert (
            w.calendar_status,
            w.calendar_reason,
            w.friday_close_at,
            w.feature_status,
            w.label_statuses,
        ) == ("ELIGIBLE" if due else "NOT_YET_CLOSED", None, close, "ABSENT", ABSENT)
        _check_counts(r)


@pytest.mark.parametrize("offset_us", [-1, 0, 1])
def test_thanksgiving_short_friday_stays_excluded_on_both_sides_of_its_actual_close(
    tmp_path, offset_us
):
    early = _t("2026-11-27", "18:00")
    cut = early + US * offset_us
    a = WeeklyAnchor(early.date(), cut)
    present = _report(tmp_path, _build((), (a,), cut))
    absent = _report(tmp_path, _build((), (), cut))
    for r, feat, targets in ((present, "EXCLUDED", EXCLUDED), (absent, "ABSENT", ABSENT)):
        w = _on(r, "2026-11-27")
        assert (
            w.calendar_status,
            w.calendar_reason,
            w.friday_close_at,
            w.feature_status,
            w.label_statuses,
        ) == ("EXCLUDED", "incomplete_feature_week", early, feat, targets)
        _check_counts(r)
    assert present.eligible_due_count == absent.eligible_due_count
    assert present.missing_due_count == absent.missing_due_count


def test_current_closure_and_future_calendar_year_boundary_are_not_interchangeable(tmp_path):
    cut = _t("2029-01-05", "22:00")
    report = _report(tmp_path, _build((), (), cut))
    good_friday = _on(report, "2028-04-14")
    assert (
        good_friday.calendar_status,
        good_friday.calendar_reason,
        good_friday.friday_close_at,
    ) == ("EXCLUDED", "target_session_closed", None)
    # Friday itself was reviewed, but its next exact calendar Monday is in 2029.
    for friday in ("2028-12-29", "2029-01-05"):
        w = _on(report, friday)
        assert (w.calendar_status, w.calendar_reason, w.friday_close_at, w.feature_status) == (
            "UNREVIEWED",
            "calendar_out_of_range",
            None,
            "ABSENT",
        )


def _store_accepts_coverage_rejects(tmp_path, stage):
    write_weekly_dataset(tmp_path, stage)
    assert read_weekly_dataset(tmp_path, stage.manifest_sha256) == stage
    with pytest.raises(ValueError):
        read_weekly_history_coverage(tmp_path, stage.manifest_sha256)


@pytest.mark.parametrize(
    "bad", ["wrong_reason", "wrong_mask", "preclose_row", "early_fix", "unreviewed_row"]
)
def test_structurally_consistent_stored_rows_still_have_to_agree_with_pinned_sessions(
    tmp_path, bad
):
    if bad == "wrong_mask":
        a = _anchor("2026-11-27", "18:00")
    elif bad == "unreviewed_row":
        a = _anchor("2028-12-22", "21:00")
    else:
        a = A
    raw = (F,) if bad == "early_fix" else ()
    cut = _t("2029-01-05", "22:00") if bad == "unreviewed_row" else _t("2026-12-01", "00:00")
    s = _build(raw, (a,), cut)
    fs, ls = list(_decode(s.feature_bytes)), list(_decode(s.label_bytes))
    if bad == "wrong_reason":
        fs[0].update(status="EXCLUDED", reason="target_session_closed")
        for row in ls:
            row.update(status="EXCLUDED", reason="target_session_closed")
    elif bad == "wrong_mask":
        fs[0]["session_mask"] = [False, True, True, True, True]
    elif bad == "preclose_row":
        fs[0]["friday_cutoff"] = "2026-03-06T20:59:59.999999Z"
    elif bad == "early_fix":
        fs[0]["friday_close"]["event_at"] = "2026-03-06T20:59:59.999999Z"
    else:
        # Use a valid older row as a template for a date beyond reviewed XNYS.
        fs[0].update(friday="2028-12-29", friday_cutoff="2028-12-29T21:00:00Z")
        for row in ls:
            row["friday"] = "2028-12-29"
    _store_accepts_coverage_rejects(tmp_path, _forge(s, _lines(fs), _lines(ls)))


@pytest.mark.parametrize("target", [0, 1, 2], ids=["monday-close", "monday-gap", "monday-intraday"])
def test_mature_label_cannot_be_known_one_microsecond_before_its_required_monday_session_fix(
    tmp_path, target
):
    close = replace(C, ingested_at=C.event_at)
    raw = ((F, close), (F, OPEN_FIX), (OPEN_FIX, close))[target]
    cut = MON_CLOSE + LATE
    valid = _build(raw, (A,), cut)
    r = _report(tmp_path, valid)
    assert r.known_label_counts == tuple(int(i == target) for i in range(3))
    lab = list(_decode(valid.label_bytes))
    boundary = MON_OPEN if target == 1 else MON_CLOSE
    lab[target]["known_at"] = (boundary - US).isoformat().replace("+00:00", "Z")
    _store_accepts_coverage_rejects(tmp_path, _forge(valid, label_blob=_lines(lab)))


def test_monday_maturity_at_the_pinned_cut_never_infers_a_later_label(tmp_path):
    raw = (F, OPEN_FIX, C)
    windows = [
        (A.cutoff, UNKNOWN),
        (MON_OPEN - US, UNKNOWN),
        (MON_OPEN, ("UNKNOWN", "KNOWN", "UNKNOWN")),
        (MON_CLOSE + LATE - US, ("UNKNOWN", "KNOWN", "UNKNOWN")),
        (MON_CLOSE + LATE, KNOWN),
    ]
    for cut, targets in windows:
        r = _report(tmp_path, _build(raw, (A,), cut))
        row = _on(r, A.friday.isoformat())
        assert (row.calendar_status, row.feature_status, row.label_statuses) == (
            "ELIGIBLE",
            "AVAILABLE",
            targets,
        )
        assert r.known_label_counts == tuple(int(t == "KNOWN") for t in targets)


def test_missing_or_damaged_requested_pin_does_not_report_coverage_from_an_older_marker(tmp_path):
    good = _build((F,), (A,), MON_OPEN)
    new = _build((F, OPEN_FIX, C), (A,), MON_CLOSE + LATE)
    old_report = _report(tmp_path, good)
    with pytest.raises(FileNotFoundError):
        read_weekly_history_coverage(tmp_path, new.manifest_sha256)
    write_weekly_dataset(tmp_path, new)
    label_path = _paths(tmp_path, new)[1]
    label_path.write_bytes(label_path.read_bytes()[:-1])
    with pytest.raises(ValueError):
        read_weekly_history_coverage(tmp_path, new.manifest_sha256)
    assert read_weekly_history_coverage(tmp_path, good.manifest_sha256) == old_report


def test_frozen_scope_reports_presence_not_observations_or_a_model(tmp_path):
    r = _report(tmp_path, _build())
    assert tuple(f.name for f in fields(r)) == (
        "series_id",
        "manifest_sha256",
        "label_cutoff",
        "years",
        "start_exclusive",
        "end_inclusive",
        "weeks",
        "eligible_due_count",
        "missing_due_count",
        "available_feature_count",
        "known_label_counts",
    )
    assert tuple(f.name for f in fields(r.weeks[-1])) == (
        "friday",
        "calendar_status",
        "calendar_reason",
        "friday_close_at",
        "feature_status",
        "label_statuses",
    )
    with pytest.raises(FrozenInstanceError):
        r.years = 10
    with pytest.raises(FrozenInstanceError):
        r.weeks[-1].feature_status = "AVAILABLE"
