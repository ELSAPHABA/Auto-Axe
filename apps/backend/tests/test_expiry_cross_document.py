"""Independent synthetic cross-document consistency; never actual contract proof."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from autoaxe.domain.calendars import FamilyState
from autoaxe.domain.expiry_cross_document import audit_contract_evidence
from autoaxe.domain.expiry_dte import ProductSessionCalendar
from autoaxe.domain.expiry_evidence import ExpiryClaim, ReviewedExpiry

DAY = date(2026, 12, 18)
LAST = DAY - timedelta(days=1)
AS_OF = datetime(2026, 12, 15, 12, tzinfo=UTC)
SEEN = AS_OF - timedelta(days=1)


def evidence():
    a = ExpiryClaim(
        candidate_date=DAY,
        family="INDEX_OPTION",
        source_id="cboe_expiry",
        evidence_key="synthetic-listed-contract",
        status=FamilyState.YES,
        session_date=DAY,
        contract_ref="SYNTHETIC-AM-20261218",
        nominal_expiry_date=DAY,
        last_trade_at=datetime(2026, 12, 17, 22, tzinfo=UTC),
        processing_at=None,
        settlement_at=None,
        settlement_basis=None,
        source_url="https://www.cboe.com/synthetic/listing",
        evidence_ref="synthetic listing",
        family_coverage=False,
    )
    b = replace(
        a,
        evidence_key="synthetic-settlement-record",
        source_url="https://www.cboe.com/synthetic/settlement",
        evidence_ref="synthetic settlement",
        last_trade_at=None,
        last_trade_date=LAST,
        settlement_at=datetime(2026, 12, 18, 14, 30, tzinfo=UTC),
        settlement_basis="AM",
        processing_date=DAY + timedelta(days=1),
    )
    records = [ReviewedExpiry(c, 1, SEEN, SEEN, 2) for c in (a, b)]
    calendar = ProductSessionCalendar(
        a.source_id,
        a.family,
        a.contract_ref or "",
        2,
        LAST,
        DAY,
        (LAST, DAY),
        SEEN,
        "synthetic calendar",
    )
    return records, calendar


def change(records, **kwargs):
    return [records[0], replace(records[1], claim=replace(records[1].claim, **kwargs))]


def test_consistent_am_contract_preserves_last_trade_and_processing_distinctions():
    records, calendar = evidence()
    result = audit_contract_evidence(records, calendar, AS_OF)
    assert result.documents == 2 and result.consistent_and_complete and not result.missing
    assert not result.source_authenticity_verified
    assert not result.current_rights_verified and not result.promotion_authorized
    assert records[1].claim.processing_at is None
    assert records[1].claim.last_trade_at is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"contract_ref": "ANOTHER-CONTRACT"},
        {"nominal_expiry_date": LAST},
        {"last_trade_date": DAY},
        {"last_trade_at": datetime(2026, 12, 17, 21, tzinfo=UTC)},
        {"evidence_key": "synthetic-listed-contract"},
        {"source_id": "occ", "source_url": "https://www.theocc.com/synthetic/listing"},
    ],
)
def test_conflicting_documents_rejected(overrides):
    records, calendar = evidence()
    with pytest.raises(ValueError):
        audit_contract_evidence(change(records, **overrides), calendar, AS_OF)


def test_explicit_same_session_does_not_hide_conflicting_settlement_time_or_basis():
    records, calendar = evidence()
    a = records[0]
    for updates in (
        {"settlement_basis": "PM"},
        {"settlement_at": datetime(2026, 12, 18, 21, tzinfo=UTC)},
    ):
        with pytest.raises(ValueError, match="conflicting settlement"):
            audit_contract_evidence(
                [replace(a, claim=replace(a.claim, **updates)), records[1]], calendar, AS_OF
            )


def test_date_only_not_timestamp_and_one_document_not_corroboration():
    records, calendar = evidence()
    result = audit_contract_evidence(
        [replace(records[0], claim=replace(records[0].claim, last_trade_at=None)), records[1]],
        None,
        AS_OF,
    )
    assert not result.consistent_and_complete
    assert result.missing == ("last_trade_timestamp", "contract_calendar")
    result = audit_contract_evidence([records[0]], calendar, AS_OF)
    assert "distinct_document_references" in result.missing
    assert "settlement_date" in result.missing


def test_fragment_or_same_reference_does_not_count_as_second_document():
    records, calendar = evidence()
    a = records[0].claim
    for overrides in (
        {"source_url": a.source_url + "#page=2"},
        {"evidence_ref": a.evidence_ref},
    ):
        result = audit_contract_evidence(change(records, **overrides), calendar, AS_OF)
        assert result.missing == ("distinct_document_references",)


def test_current_version_and_pit_boundary_are_required_not_inferred():
    records, calendar = evidence()
    for invalid in (
        replace(records[1], permission_version=3),
        replace(records[1], available_at=AS_OF + timedelta(seconds=1)),
    ):
        with pytest.raises(ValueError, match="scope, grant version or PIT"):
            audit_contract_evidence([records[0], invalid], calendar, AS_OF)
    for invalid_calendar in (
        replace(calendar, permission_version=3),
        replace(calendar, available_at=AS_OF + timedelta(seconds=1)),
        replace(calendar, contract_ref="OTHER"),
    ):
        with pytest.raises(ValueError, match="calendar scope"):
            audit_contract_evidence(records, invalid_calendar, AS_OF)


def test_contract_calendar_missing_session_is_conflict_not_zero_dte():
    records, calendar = evidence()
    with pytest.raises(ValueError, match="absent from reviewed calendar"):
        audit_contract_evidence(records, replace(calendar, sessions=(DAY,)), AS_OF)
    result = audit_contract_evidence(
        records, replace(calendar, coverage_start=DAY, sessions=(DAY,)), AS_OF
    )
    assert result.missing == ("contract_calendar_coverage",)


def test_later_last_trade_and_conflicting_effective_session_fail():
    records, calendar = evidence()
    with pytest.raises(ValueError, match="effective session"):
        audit_contract_evidence(
            [replace(records[0], claim=replace(records[0].claim, session_date=LAST)), records[1]],
            calendar,
            AS_OF,
        )
    day_after = DAY + timedelta(days=1)
    a = replace(records[0], claim=replace(records[0].claim, last_trade_at=None))
    with pytest.raises(ValueError, match="last trade after"):
        audit_contract_evidence(
            [a, replace(records[1], claim=replace(records[1].claim, last_trade_date=day_after))],
            calendar,
            AS_OF,
        )
