"""Independent administrator review, atomic promotion, and PIT guidance reads."""

import hashlib
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from autoaxe.domain.calendars import EventRevision, PolicyReviewEvidence
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.policy_decision_scope import KINDS, METRICS
from autoaxe.domain.reviewed_documents import (
    CompanyGuidance,
    IssuerGuidance,
    PolicyDecision,
    ReviewedDocument,
)
from autoaxe.domain.types import utc_datetime
from autoaxe.infrastructure.event_store import persist_event, require_event_permission
from autoaxe.infrastructure.market_store import PermissionDenied, verify_connection

ADAPTER: TypeAdapter[PolicyDecision | CompanyGuidance | IssuerGuidance] = TypeAdapter(
    ReviewedDocument
)


def candidate_payload(
    candidate: PolicyDecision | CompanyGuidance | IssuerGuidance,
) -> dict[str, Any]:
    payload = candidate.model_dump(mode="json")
    # Preserve all historical candidate hashes when the new field is unknown.
    if isinstance(candidate, PolicyDecision) and candidate.effective_date is None:
        payload.pop("effective_date", None)
    if isinstance(candidate, PolicyDecision) and candidate.capture_id is None:
        payload.pop("capture_id", None)
    if isinstance(candidate, CompanyGuidance) and candidate.capture_id is None:
        payload.pop("capture_id", None)
    return payload


def source_of(candidate: PolicyDecision | CompanyGuidance | IssuerGuidance) -> str:
    if isinstance(candidate, PolicyDecision):
        return KINDS[candidate.kind]
    return "nvda_ir" if isinstance(candidate, IssuerGuidance) else "sec_edgar"


def issuer_capture_evidence(
    conn: Connection[Any], candidate: IssuerGuidance, version: int
) -> dict[str, Any]:
    row = conn.execute(
        """SELECT document_key,source_url,captured_at,rendered_text,raw_sha256,parse_status
           FROM ops.official_document_inbox WHERE id=%s AND source_id='nvda_ir'
           AND permission_version=%s""",
        (candidate.capture_id, version),
    ).fetchone()
    if (
        row is None
        or row[:3]
        != (
            hashlib.sha256(candidate.source_url.encode()).hexdigest(),
            candidate.source_url,
            candidate.first_seen_at,
        )
        or not row[3].strip()
        or hashlib.sha256(row[3].encode()).hexdigest() != candidate.document_sha256
        or row[5] != "review_required"
    ):
        raise PermissionDenied("issuer capture evidence mismatch")
    return {
        "capture_id": str(candidate.capture_id),
        "raw_sha256": row[4],
        "document_ref": canonical_sha256([candidate.source_url, row[4]]),
    }


def verify_policy_capture(conn: Connection[Any], candidate: PolicyDecision, version: int) -> None:
    """New decision paths require the exact current-permission inbox rendering."""
    if candidate.kind == "boj_policy":
        return  # Legacy independently reviewed BOJ documents retain their hashes.
    if candidate.capture_id is None:
        raise PermissionDenied("policy capture evidence required")
    row = conn.execute(
        """SELECT document_key,source_url,captured_at,rendered_text,parse_status
           FROM ops.official_document_inbox
           WHERE id=%s AND source_id=%s AND permission_version=%s""",
        (candidate.capture_id, source_of(candidate), version),
    ).fetchone()
    if (
        row is None
        or row[:3]
        != (candidate.decision_date.isoformat(), candidate.source_url, candidate.first_seen_at)
        or not row[3].strip()
        or hashlib.sha256(row[3].encode()).hexdigest() != candidate.document_sha256
        or row[4] != "review_required"
    ):
        raise PermissionDenied("policy capture evidence mismatch")


def guidance_capture_evidence(
    conn: Connection[Any], candidate: CompanyGuidance, version: int
) -> dict[str, Any]:
    """Bind an optional reviewed capture to the exact immutable inbox record.

    Offline administrator review remains supported, without claiming a
    scheduler capture or verified SEC acceptance timestamp.
    """
    if candidate.capture_id is None:
        return {}
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """SELECT * FROM ops.official_document_inbox
               WHERE id=%s AND source_id='sec_edgar' AND permission_version=%s""",
            (candidate.capture_id, version),
        ).fetchone()
    if (
        row is None
        or row["document_key"] != f"{candidate.cik}:{candidate.accession}"
        or row["source_url"] != candidate.source_url
        or row["captured_at"] != candidate.first_seen_at
        or not row["rendered_text"].strip()
        or hashlib.sha256(row["rendered_text"].encode()).hexdigest() != candidate.document_sha256
    ):
        raise PermissionDenied("guidance capture evidence mismatch")
    original = row["candidate"]
    acceptance = None
    if original is not None:
        if canonical_sha256(original) != row["candidate_hash"]:
            raise PermissionDenied("guidance capture hash mismatch")
        parsed = CompanyGuidance.model_validate(original)
        if (
            parsed.cik != candidate.cik
            or parsed.accession != candidate.accession
            or parsed.source_url != candidate.source_url
            or parsed.document_sha256 != candidate.document_sha256
            or parsed.first_seen_at != candidate.first_seen_at
            or parsed.issued_at != candidate.issued_at
        ):
            raise PermissionDenied("guidance capture candidate mismatch")
        acceptance = parsed.issued_at
    return {
        "capture_id": str(candidate.capture_id),
        "raw_sha256": row["raw_sha256"],
        "sec_accepted_at": acceptance.isoformat() if acceptance else None,
    }


def record_review(
    conn: Connection[Any],
    candidate: PolicyDecision | CompanyGuidance | IssuerGuidance,
    *,
    expected_hash: str,
    reviewer_ref: str,
    evidence_ref: str,
) -> str:
    """Admin-only insert via DB grants; not exposed by BFF or collector.

    Administrator explicitly confirms the candidate hash after source review.
    Runtime DB roles have no INSERT privilege on this table.
    """
    source = source_of(candidate)
    payload = candidate_payload(candidate)
    digest = canonical_sha256(payload)
    if expected_hash != digest:
        raise ValueError("candidate hash changed")
    ADAPTER.validate_python(payload)  # Do not trust an unchecked model_copy from a caller.
    if not 1 <= len(reviewer_ref.strip()) <= 256 or not 1 <= len(evidence_ref.strip()) <= 512:
        raise ValueError("reviewer and source evidence required")
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("source:" + source,))
    row = conn.execute(
        """SELECT permission_version,clock_timestamp() FROM catalog.source_registry
           WHERE source_id=%s AND permission_status='approved' AND enabled
             AND free_only AND allow_fetch AND allow_storage
             AND verified_at<=clock_timestamp() AND evidence_ref ~ '[^[:space:]]'""",
        (source,),
    ).fetchone()
    if row is None or candidate.first_seen_at > row[1]:
        raise PermissionDenied("source permission or capture time invalid")
    if isinstance(candidate, CompanyGuidance):
        guidance_capture_evidence(conn, candidate, row[0])
    elif isinstance(candidate, IssuerGuidance):
        issuer_capture_evidence(conn, candidate, row[0])
    else:
        verify_policy_capture(conn, candidate, row[0])
    result = conn.execute(
        """INSERT INTO ops.official_document_reviews
           (id,source_id,permission_version,candidate,candidate_hash,reviewer_ref,evidence_ref)
           VALUES (%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT(source_id,permission_version,candidate_hash) DO NOTHING
           RETURNING id""",
        (str(uuid4()), source, row[0], Jsonb(payload), digest, reviewer_ref, evidence_ref),
    ).fetchone()
    if result is None:
        result = conn.execute(
            """SELECT id FROM ops.official_document_reviews
               WHERE source_id=%s AND permission_version=%s AND candidate_hash=%s""",
            (source, row[0], digest),
        ).fetchone()
    assert result is not None
    return str(result[0])


def promote_review(conn: Connection[Any], review_id: str) -> str:
    """Publish only a checked immutable hash with current permission."""
    verify_connection(conn, write=True)
    with conn.cursor(row_factory=dict_row) as cur:
        review = cur.execute(
            "SELECT * FROM ops.official_document_reviews WHERE id=%s", (review_id,)
        ).fetchone()
    if review is None:
        raise PermissionDenied("independent document review missing")
    source = review["source_id"]
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("source:" + source,))
    version = require_event_permission(conn, source)
    if version != review["permission_version"]:
        raise PermissionDenied("document permission changed")
    candidate = ADAPTER.validate_python(review["candidate"])
    if (
        canonical_sha256(candidate_payload(candidate)) != review["candidate_hash"]
        or source_of(candidate) != source
    ):
        raise PermissionDenied("document review hash mismatch")
    if conn.execute(
        "SELECT 1 FROM ops.official_document_promotions WHERE review_id=%s", (review_id,)
    ).fetchone():
        return "duplicate"
    clock = conn.execute("SELECT clock_timestamp()").fetchone()
    assert clock is not None
    now = clock[0]
    if not candidate.first_seen_at <= review["reviewed_at"] <= now:
        raise PermissionDenied("document review time invalid")
    if isinstance(candidate, PolicyDecision):
        verify_policy_capture(conn, candidate, version)
        # Range endpoints remain independent; single rates have a separate identity.
        for metric, bound in METRICS[source].items():
            value = candidate.low if bound == "low" else candidate.high
            persist_event(
                conn,
                EventRevision(
                    f"{metric}:{candidate.decision_date.isoformat()}",
                    source,
                    None,
                    candidate.issued_at,
                    candidate.first_seen_at,
                    now,
                    value,
                    None,
                    None,
                    "percent",
                    1,
                    candidate.source_url,
                    policy_review=PolicyReviewEvidence(
                        str(review_id),
                        review["candidate_hash"],
                        candidate.document_sha256,
                        candidate.effective_date,
                    ),
                ),
                expected_permission_version=version,
            )
    elif isinstance(candidate, IssuerGuidance):
        capture = issuer_capture_evidence(conn, candidate, version)
        document_ref = capture["document_ref"]
        for item in candidate.values:
            evidence = {
                "document_sha256": candidate.document_sha256,
                "candidate_hash": review["candidate_hash"],
                "source_kind": "issuer_direct_guidance",
                **capture,
            }
            inserted = conn.execute(
                """INSERT INTO indicators.corporate_guidance
                   (id,cik,source_id,document_ref,fiscal_period,metric,basis,low,high,unit,
                    first_seen_at,review_status,source_url,evidence,available_at,
                    issued_at,permission_version,review_id)
                   VALUES (%s,%s,'nvda_ir',%s,%s,%s,%s,%s,%s,%s,%s,'checked',%s,%s,%s,%s,%s,%s)
                   ON CONFLICT ON CONSTRAINT guidance_ir_identity DO NOTHING
                   RETURNING id""",
                (
                    str(uuid4()),
                    candidate.cik,
                    document_ref,
                    item.fiscal_period,
                    item.metric,
                    item.basis,
                    Decimal(item.low),
                    Decimal(item.high),
                    item.unit,
                    candidate.first_seen_at,
                    candidate.source_url,
                    Jsonb(evidence),
                    now,
                    candidate.issued_at,
                    version,
                    review_id,
                ),
            ).fetchone()
            if inserted is None:
                prior = conn.execute(
                    """SELECT low,high,unit,source_url,evidence,issued_at,permission_version
                       FROM indicators.corporate_guidance WHERE source_id='nvda_ir'
                       AND cik=%s AND document_ref=%s AND fiscal_period=%s
                       AND metric=%s AND basis=%s AND permission_version=%s""",
                    (
                        candidate.cik,
                        document_ref,
                        item.fiscal_period,
                        item.metric,
                        item.basis,
                        version,
                    ),
                ).fetchone()
                if (
                    prior is None
                    or prior[:4]
                    != (Decimal(item.low), Decimal(item.high), item.unit, candidate.source_url)
                    or prior[4].get("document_sha256") != candidate.document_sha256
                    or prior[5] != candidate.issued_at
                    or prior[6] != version
                ):
                    raise ValueError("conflicting or differently authorized immutable IR document")
    else:
        capture_evidence = guidance_capture_evidence(conn, candidate, version)
        for item in candidate.values:
            # A new filing accession is a new immutable observation. Conflicting
            # values for the same accession/scope are not overwritten.
            evidence = {
                "document_sha256": candidate.document_sha256,
                "candidate_hash": review["candidate_hash"],
                "source_kind": "issuer_guidance",
                **capture_evidence,
            }
            row = conn.execute(
                """INSERT INTO indicators.corporate_guidance
                   (id,cik,accession,fiscal_period,metric,basis,low,high,unit,
                    first_seen_at,review_status,source_url,evidence,available_at,
                    issued_at,permission_version,review_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'checked',%s,%s,%s,%s,%s,%s)
                   ON CONFLICT(cik,accession,fiscal_period,metric,basis) DO NOTHING
                   RETURNING id""",
                (
                    str(uuid4()),
                    candidate.cik,
                    candidate.accession,
                    item.fiscal_period,
                    item.metric,
                    item.basis,
                    Decimal(item.low),
                    Decimal(item.high),
                    item.unit,
                    candidate.first_seen_at,
                    candidate.source_url,
                    Jsonb(evidence),
                    now,
                    candidate.issued_at,
                    version,
                    review_id,
                ),
            ).fetchone()
            if row is None:
                prior = conn.execute(
                    """SELECT low,high,unit,source_url,evidence,issued_at,review_id
                       FROM indicators.corporate_guidance
                       WHERE cik=%s AND accession=%s AND fiscal_period=%s
                         AND metric=%s AND basis=%s""",
                    (
                        candidate.cik,
                        candidate.accession,
                        item.fiscal_period,
                        item.metric,
                        item.basis,
                    ),
                ).fetchone()
                if (
                    not prior
                    or prior[6] is None
                    or prior[:4]
                    != (Decimal(item.low), Decimal(item.high), item.unit, candidate.source_url)
                    or prior[4].get("document_sha256") != candidate.document_sha256
                    or prior[5] != candidate.issued_at
                ):
                    raise ValueError("conflicting guidance for immutable filing")
    conn.execute(
        "INSERT INTO ops.official_document_promotions(review_id) VALUES (%s)", (review_id,)
    )
    return "promoted"


def query_guidance(
    conn: Connection[Any],
    *,
    cutoff: datetime,
    private_use: bool,
    cik: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    verify_connection(conn, write=False)
    utc_datetime(cutoff)
    if not 1 <= limit <= 200:
        raise ValueError("invalid guidance limit")
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            """SELECT g.cik,g.accession,g.source_id,g.document_ref,g.fiscal_period,
                      g.metric,g.basis,g.low,g.high,g.unit,
                      g.source_url,g.issued_at,g.first_seen_at,g.available_at,
                      g.review_id::text AS review_id,
                      g.evidence->>'document_sha256' AS document_sha256,
                      g.evidence->>'candidate_hash' AS candidate_hash,
                      g.evidence->>'capture_id' AS capture_id,
                      g.evidence->>'raw_sha256' AS raw_sha256,
                      g.evidence->>'sec_accepted_at' AS sec_accepted_at
               FROM indicators.corporate_guidance g
               JOIN catalog.source_registry r ON r.source_id=g.source_id
               WHERE g.review_id IS NOT NULL AND g.review_status='checked'
                 AND g.available_at<=%s AND r.permission_status='approved' AND r.enabled
                 AND r.free_only AND r.allow_fetch AND r.allow_storage
                 AND (r.allow_redistribution OR %s::boolean)
                 AND r.verified_at<=clock_timestamp() AND r.evidence_ref ~ '[^[:space:]]'
                 AND (g.source_id='sec_edgar' OR r.permission_version=g.permission_version)
                 AND (%s::text IS NULL OR g.cik=%s)
               ORDER BY g.available_at DESC,g.cik,g.source_id,g.accession,
                        g.document_ref,g.metric,g.basis LIMIT %s""",
            (cutoff, private_use, cik, cik, limit),
        ).fetchall()
    return rows
