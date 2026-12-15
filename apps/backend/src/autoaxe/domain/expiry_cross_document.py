"""Offline consistency preflight for existing reviewed expiry evidence.

Never creates a claim, review, permission, or observation. References are
operator-supplied metadata, not cryptographic authentication of source documents.
"""

from dataclasses import dataclass
from datetime import date, datetime

from autoaxe.domain.calendars import FamilyState
from autoaxe.domain.expiry_dte import ProductSessionCalendar
from autoaxe.domain.expiry_evidence import ET, ReviewedExpiry
from autoaxe.domain.types import utc_datetime


@dataclass(frozen=True)
class CrossDocumentCheck:
    documents: int
    missing: tuple[str, ...]
    consistent_and_complete: bool
    source_authenticity_verified: bool = False
    current_rights_verified: bool = False
    promotion_authorized: bool = False


def _unique[T](values: list[T | None], name: str) -> T | None:
    present = {value for value in values if value is not None}
    if len(present) > 1:
        raise ValueError(f"conflicting {name} evidence")
    return next(iter(present), None)


def _date_and_stamp(
    dates: list[date | None], stamps: list[datetime | None], name: str
) -> tuple[date | None, datetime | None]:
    stamp = _unique(stamps, name + " timestamp")
    day = _unique(
        dates + [value.astimezone(ET).date() for value in stamps if value is not None],
        name + " date",
    )
    return day, stamp


def audit_contract_evidence(
    records: list[ReviewedExpiry],
    calendar: ProductSessionCalendar | None,
    as_of: datetime,
) -> CrossDocumentCheck:
    """Check an explicitly selected same-contract, current-revision evidence set.

    This is a conservative additional preflight, not the runtime classification
    rule. Callers must independently select current revisions and verify
    document content, standard-contract status, reviewer and source grants.
    """
    utc_datetime(as_of)
    if not 1 <= len(records) <= 32:
        raise ValueError("invalid evidence count")
    first = records[0]
    base = first.claim
    keys: set[str] = set()
    refs: set[str] = set()
    urls: set[str] = set()
    for record in records:
        claim = record.claim
        if (
            claim.status != FamilyState.YES
            or not claim.contract_ref
            or claim.family_coverage
            or (claim.source_id, claim.family, claim.candidate_date, claim.contract_ref)
            != (base.source_id, base.family, base.candidate_date, base.contract_ref)
            or record.permission_version != first.permission_version
            or record.available_at > as_of
        ):
            raise ValueError("inconsistent contract scope, grant version or PIT")
        if claim.evidence_key in keys:
            raise ValueError("duplicate or superseded evidence key")
        keys.add(claim.evidence_key)
        # Fragments of a single document must not count as independent URLs.
        urls.add(claim.source_url.split("#", 1)[0])
        refs.add(claim.evidence_ref)
    claims = [record.claim for record in records]
    session = _unique([claim.session_date for claim in claims], "effective session")
    assert session is not None
    _unique([claim.nominal_expiry_date for claim in claims], "nominal expiry")
    last_day, last_stamp = _date_and_stamp(
        [claim.last_trade_date for claim in claims],
        [claim.last_trade_at for claim in claims],
        "last trade",
    )
    _date_and_stamp(
        [claim.processing_date for claim in claims],
        [claim.processing_at for claim in claims],
        "processing",
    )
    settle_day, settle_stamp = _date_and_stamp(
        [claim.settlement_date for claim in claims],
        [claim.settlement_at for claim in claims],
        "settlement",
    )
    bases: list[str | None] = [claim.settlement_basis for claim in claims]
    basis = _unique(bases, "settlement basis")
    if last_day is not None and last_day > session:
        raise ValueError("last trade after effective session")
    if settle_day is not None and settle_day != session:
        raise ValueError("settlement disagrees with effective session")
    # Do not require processing on the expiry day; holiday/exercise processing
    # can differ. Date-only evidence is not manufactured into a timestamp.
    missing: list[str] = []
    if len(urls) < 2 or len(refs) < 2:
        missing.append("distinct_document_references")
    for value, name in (
        (last_day, "last_trade_date"),
        (last_stamp, "last_trade_timestamp"),
        (settle_day, "settlement_date"),
        (settle_stamp, "settlement_timestamp"),
        (basis, "settlement_basis"),
    ):
        if value is None:
            missing.append(name)
    if calendar is None:
        missing.append("contract_calendar")
    else:
        if (
            (calendar.source_id, calendar.family, calendar.contract_ref)
            != (base.source_id, base.family, base.contract_ref)
            or calendar.permission_version != first.permission_version
            or calendar.available_at > as_of
        ):
            raise ValueError("inconsistent contract calendar scope, grant version or PIT")
        for day in (session, last_day):
            if day is None:
                continue
            if not calendar.coverage_start <= day <= calendar.coverage_end:
                if "contract_calendar_coverage" not in missing:
                    missing.append("contract_calendar_coverage")
            elif day not in calendar.sessions:
                raise ValueError("contract date absent from reviewed calendar")
    return CrossDocumentCheck(len(urls), tuple(missing), not missing)
