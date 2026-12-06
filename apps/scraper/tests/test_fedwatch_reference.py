"""Reference-shaped FedWatch data stays valid while the DOM and meeting count vary."""

import csv
import json
from datetime import UTC, date, datetime, timedelta

import pytest

from autoaxe_scraper import fedwatch_archive as archive
from autoaxe_scraper import fedwatch_reference as reference
from autoaxe_scraper.parsers import SchemaChanged


def snapshot(*, today: date):
    date_label = (today + timedelta(days=10)).strftime("%d %b %Y")
    return {
        "dateHint": date_label,
        "tables": [
            {
                "rows": [
                    ["Meeting Date", "Contract", "Expiration", "Mid Price"],
                    [date_label, "ZQZ6", "31 Dec 2026", "95.75"],
                ]
            },
            {
                "rows": [
                    ["Target Rate (bps)", "PROBABILITY(%)"],
                    ["NOW *", "1 DAY", "1 WEEK", "1 MONTH"],
                    ["375-400 (Current)", "93%", "91%", "90%", "80%"],
                    ["400-425", "7%", "9%", "10%", "20%"],
                    ["* Data as of 1 1 2026 11:59:51 CT"],
                ]
            },
        ],
        "text": "EASE NO CHANGE HIKE\n0% 93% 7%",
    }


@pytest.mark.parametrize(
    "value,expected",
    [
        ("29 Jul 2027", date(2027, 7, 29)),
        ("29 Jul27", date(2027, 7, 29)),
        ("29 7月 2027", date(2027, 7, 29)),
        ("29 7月27", date(2027, 7, 29)),
        ("29 727", date(2027, 7, 29)),
        ("29 7 2027", date(2027, 7, 29)),
    ],
)
def test_reference_date_formats(value, expected):
    assert reference.parse_date(value, today=date(2026, 12, 6)) == expected


def test_reference_dom_and_comparisons_and_local_exports(tmp_path):
    today = datetime.now(UTC).date()
    raw = snapshot(today=today)
    label = (today + timedelta(days=10)).strftime("%d %b %Y")
    record, normalized = reference.parse_meeting(raw, label, today=today)
    assert record["contract"] == "ZQZ6"
    assert record["mid_price"] == "95.75"
    assert record["summary"] == {"ease": "0", "no_change": "93", "hike": "7"}
    assert record["rate_probabilities"][0]["day1"] == "91"
    assert record["rate_probabilities"][0]["week1"] == "90"
    assert record["rate_probabilities"][0]["month1"] == "80"
    assert normalized["value"] == "7"
    assert len(normalized["details"]["meetings"]) == 1

    daily, history, added = reference.write_snapshots(
        [record], tmp_path, source_url=archive.ORIGIN, snapshot_date=today
    )
    assert added == 2
    assert json.loads(daily.read_text(encoding="utf-8"))["meetings"] == [record]
    with history.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 2
    assert rows[0]["prob_1d"] == "91"
    assert rows[0]["is_most_likely"] == "1"
    assert archive.parse_history(history.read_bytes(), today=today)["value"] == "7"
    assert archive.parse_daily(daily.read_bytes(), snapshot=today, today=today)["value"] == "7"
    # Re-running the same snapshot day does not duplicate the CSV rows.
    reference.write_snapshots([record], tmp_path, source_url=archive.ORIGIN, snapshot_date=today)
    assert len(list(csv.DictReader(history.open(encoding="utf-8", newline="")))) == 2


def test_reference_finds_target_rate_table_without_probability_heading():
    today = datetime.now(UTC).date()
    raw = snapshot(today=today)
    raw["tables"].insert(0, {"rows": [["Target Rate (bps)"], ["not a rate row"]]})
    raw["tables"][2]["rows"][0] = ["TARGET  RATE  ( BPS )"]
    raw["tables"][2]["rows"][1] = ["NOW *", "1 DAY", "1 WEEK", "1 MONTH"]
    label = (today + timedelta(days=10)).strftime("%d %b %Y")
    record, normalized = reference.parse_meeting(raw, label, today=today)
    assert record["rate_probabilities"][0]["now"] == "93"
    assert record["rate_probabilities"][0]["day1"] == "91"
    assert normalized["value"] == "7"


def test_reference_text_fallback_and_missing_comparisons():
    today = datetime.now(UTC).date()
    label = (today + timedelta(days=10)).strftime("%d %b %Y")
    raw = {
        "dateHint": label,
        "tables": [],
        "text": (
            "EASE\nTARGET RATE (BPS) PROBABILITY(%)\n"
            "375-400 (Current)\t93%\t91%\t90%\t80%\n"
            "400-425\t7%\t9%\t10%\t20%"
        ),
    }
    record, candidate = reference.parse_meeting(raw, label, today=today)
    assert record["rate_probabilities"][0]["now"] == "93"
    assert candidate["value"] == "7"


def test_displayed_meeting_date_never_falls_back_to_requested_tab():
    today = datetime.now(UTC).date()
    raw = snapshot(today=today)
    requested = (today + timedelta(days=52)).strftime("%d %b %Y")
    observed = (today + timedelta(days=10)).isoformat()

    # A different tab label does not change the date read from the visible DOM.
    record, _ = reference.parse_meeting(raw, requested, today=today)
    assert record["meeting_date"] == observed
    assert record["tab_label"] == requested

    # With no displayed date, the requested tab cannot supply evidence.
    raw["dateHint"] = ""
    raw["tables"][0]["rows"] = [["Contract", "Expiration"], ["ZQZ6", "31 Dec 2026"]]
    with pytest.raises(SchemaChanged, match="displayed meeting date unavailable"):
        reference.parse_meeting(raw, requested, today=today)


def test_displayed_meeting_date_rejects_conflicting_visible_values():
    today = datetime.now(UTC).date()
    raw = snapshot(today=today)
    raw["dateHint"] = (today + timedelta(days=52)).strftime("%d %b %Y")
    tab_label = (today + timedelta(days=10)).strftime("%d %b %Y")
    with pytest.raises(SchemaChanged, match="displayed meeting dates disagree"):
        reference.parse_meeting(raw, tab_label, today=today)


def test_reference_accepts_case_changed_current_marker():
    today = datetime.now(UTC).date()
    raw = snapshot(today=today)
    raw["tables"][1]["rows"][2][0] = "375-400 (current)"
    label = (today + timedelta(days=10)).strftime("%d %b %Y")
    record, _ = reference.parse_meeting(raw, label, today=today)
    assert record["rate_probabilities"][0]["range"] == "375-400 (Current)"


def test_visible_summary_mismatch_rejected():
    today = datetime.now(UTC).date()
    raw = snapshot(today=today)
    raw["text"] = "EASE NO CHANGE HIKE\n0% 90% 10%"
    label = (today + timedelta(days=10)).strftime("%d %b %Y")
    with pytest.raises(SchemaChanged, match="summary disagrees"):
        reference.parse_meeting(raw, label, today=today)


@pytest.mark.parametrize("invalid", ["missing-now", "comparison-partial", "comparison-total"])
def test_reference_rejects_bad_distributions(invalid):
    today = datetime.now(UTC).date()
    raw = snapshot(today=today)
    cells = raw["tables"][1]["rows"]
    if invalid == "missing-now":
        cells[2][1] = ""
    elif invalid == "comparison-partial":
        cells[2][2] = ""
    else:
        cells[2][2] = "88%"
    label = (today + timedelta(days=10)).strftime("%d %b %Y")
    with pytest.raises(SchemaChanged):
        reference.parse_meeting(raw, label, today=today)


def test_reference_does_not_publish_partial_capture(tmp_path):
    with pytest.raises(SchemaChanged):
        reference.write_snapshots([], tmp_path, source_url=archive.ORIGIN)
    assert not (tmp_path / "fedwatch_history.csv").exists()
