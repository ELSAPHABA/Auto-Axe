"""Job-to-original evidence; never infer historical readiness or commit order."""

from typing import Annotated, Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import Field

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import Hash
from autoaxe.infrastructure.market_store import verify_connection

PROTOCOL = "collection-originals-v1"
MAX_CANDIDATES = 1000


class Original(Model):
    series_version: Annotated[int, Field(strict=True, ge=1)]
    event_id: Id
    observation_id: Id
    envelope_hash: Hash


class Result(Model):
    job_id: Id
    series_id: Id
    source_id: Id
    owner_ref: str
    attempt: Annotated[int, Field(strict=True, ge=1)]
    permission_version: int
    mapping_version: int
    finished_at: Time
    before_version: Annotated[int, Field(strict=True, ge=0)]
    after_version: Annotated[int, Field(strict=True, ge=0)]
    candidate_count: Annotated[int, Field(strict=True, ge=0, le=MAX_CANDIDATES)]
    originals: Annotated[tuple[Original, ...], Field(max_length=MAX_CANDIDATES)]


def originals(
    conn: Connection[Any],
    sid: str,
    source: str,
    before: int,
    after: int,
    *,
    permission: int,
    mapping: int,
) -> tuple[Original, ...]:
    if not 0 <= after - before <= MAX_CANDIDATES:
        raise ValueError("collection provenance range")
    rows = conn.execute(
        """SELECT w.series_version,w.event_id::text,w.envelope,o.permission_version,
                  o.mapping_version,o.series_version,o.revision,o.source_event_at,
                  o.available_at,o.quality
           FROM market.workflow_observation_events w
           JOIN market.source_events e ON e.series_id=w.series_id
             AND e.observation_id=(w.envelope->'payload'->>'observation_id')::uuid
           JOIN market.observations o ON (o.partition_at,o.observation_id)
             =(e.partition_at,e.observation_id) AND o.series_id=e.series_id
           WHERE w.series_id=%s AND w.series_version>%s AND w.series_version<=%s
           ORDER BY w.series_version""",
        (sid, before, after),
    ).fetchall()
    if len(rows) != after - before:
        raise ValueError("collection provenance missing original")
    result = []
    for version, (number, ident, raw, *pins) in enumerate(rows, before + 1):
        event = ObservationEvent.model_validate(raw)
        if (
            number != version
            or event.event_id != ident
            or event.series_id != sid
            or event.aggregate_id != sid
            or event.aggregate_version != version
            or event.source != source
            or event.origin_db != "autoaxe_market"
            or event.model_dump(mode="json") != raw
            or pins
            != [
                permission,
                mapping,
                version,
                event.payload.revision,
                event.source_event_at,
                event.available_at,
                event.payload.quality,
            ]
        ):
            raise ValueError("collection provenance original binding")
        result.append(
            Original(
                series_version=version,
                event_id=ident,
                observation_id=event.payload.observation_id,
                envelope_hash=canonical_sha256(raw),
            )
        )
    return tuple(result)


def job_row(conn: Connection[Any], job_id: str) -> tuple[Any, ...] | None:
    return conn.execute(
        """SELECT kind,owner_ref,input_ref,attempt,status,finished_at,result_ref
           FROM ops.jobs WHERE id=%s""",
        (job_id,),
    ).fetchone()


def series_head(conn: Connection[Any], sid: str) -> int:
    row = conn.execute(
        "SELECT version FROM market.series_versions WHERE series_id=%s",
        (sid,),
    ).fetchone()
    return int(row[0]) if row else 0


def record(
    conn: Connection[Any],
    job_id: str,
    sid: str,
    source: str,
    permission: int,
    mapping: int,
    before: int,
    inserted: int,
    count: int,
) -> Result:
    """Caller owns source lock and successful lease-fenced write transaction."""
    verify_connection(conn, write=True)
    row = job_row(conn, job_id)
    if (
        row is None
        or row[0] != "collect"
        or row[2] != {"series_id": sid}
        or row[4] != "succeeded"
        or row[5] is None
        or row[6] != {"candidate_count": count, "collection_evidence": PROTOCOL}
    ):
        raise ValueError("collection provenance job binding")
    after = series_head(conn, sid)
    if not 0 <= inserted <= count <= MAX_CANDIDATES or after - before != inserted:
        raise ValueError("collection provenance inserted count")
    proof = Result(
        job_id=job_id,
        series_id=sid,
        source_id=source,
        owner_ref=row[1],
        attempt=row[3],
        permission_version=permission,
        mapping_version=mapping,
        finished_at=row[5],
        before_version=before,
        after_version=after,
        candidate_count=count,
        originals=originals(
            conn,
            sid,
            source,
            before,
            after,
            permission=permission,
            mapping=mapping,
        ),
    )
    raw = proof.model_dump(mode="json")
    digest = canonical_sha256(raw)
    conn.execute(
        "INSERT INTO market.workflow_collection_results(job_id,proof,proof_hash) VALUES (%s,%s,%s)",
        (job_id, Jsonb(raw), digest),
    )
    # Same successful job transaction, not a second job status transition.
    if (
        conn.execute(
            "UPDATE ops.jobs SET result_ref=result_ref || %s WHERE id=%s AND status='succeeded'",
            (Jsonb({"collection_proof_hash": digest}), job_id),
        ).rowcount
        != 1
    ):
        raise ValueError("collection provenance job update")
    return proof


def read(conn: Connection[Any], job_id: str) -> Result | None:
    """Verify a complete job result, or return None for an unmarked legacy job."""
    row = job_row(conn, job_id)
    saved = conn.execute(
        "SELECT proof,proof_hash FROM market.workflow_collection_results WHERE job_id=%s",
        (job_id,),
    ).fetchone()
    marked = bool(
        row and isinstance(row[6], dict) and row[6].get("collection_evidence") == PROTOCOL
    )
    if not marked and saved is None:
        return None
    if not marked or saved is None or row is None:
        raise ValueError("collection provenance proof missing or unexpected")
    proof = Result.model_validate(saved[0])
    if (
        proof.model_dump(mode="json") != saved[0]
        or canonical_sha256(saved[0]) != saved[1]
        or proof.job_id != job_id
        or row
        != (
            "collect",
            proof.owner_ref,
            {"series_id": proof.series_id},
            proof.attempt,
            "succeeded",
            proof.finished_at,
            {
                "candidate_count": proof.candidate_count,
                "collection_evidence": PROTOCOL,
                "collection_proof_hash": saved[1],
            },
        )
        or not 0 <= proof.after_version - proof.before_version <= proof.candidate_count
        or proof.originals
        != originals(
            conn,
            proof.series_id,
            proof.source_id,
            proof.before_version,
            proof.after_version,
            permission=proof.permission_version,
            mapping=proof.mapping_version,
        )
    ):
        raise ValueError("collection provenance proof binding")
    return proof


def classify(
    conn: Connection[Any],
    proof: Result,
    original: Original,
) -> Literal["response", "independent"]:
    """A complete job's exact output set, not a timestamp-based guess."""
    if originals(
        conn,
        proof.series_id,
        proof.source_id,
        original.series_version - 1,
        original.series_version,
        permission=proof.permission_version,
        mapping=proof.mapping_version,
    ) != (original,):
        raise ValueError("collection attribution original mismatch")
    return "response" if original in proof.originals else "independent"
