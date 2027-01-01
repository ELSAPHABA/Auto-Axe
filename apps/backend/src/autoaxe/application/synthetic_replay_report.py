"""Read-only, aggregate-only export of one exact completed synthetic replay job."""

import json
import re
from hashlib import sha256

from autoaxe.application.synthetic_replay_runner import (
    Connect,
    _check_connection,
    _target,
    validate_target,
)
from autoaxe.domain.replay_job_request import decode_replay_job_request
from autoaxe.domain.workflow_core import Truth
from autoaxe.domain.workflow_replay import replay_workflow_conditions
from autoaxe.infrastructure import replay_jobs

FORMAT = "synthetic-replay-report-v1"
SCOPE = "SYNTHETIC_CONDITION_REPLAY"


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def export_completed_replay_report(
    connect: Connect,
    *,
    owner: str,
    job_id: str,
    request_sha256: str,
    checkpoint_sha256: str,
) -> bytes:
    """Verify both independent pins and export aggregate condition results only.

    The original evaluator is replayed, never deserialized from saved RunState.
    The S17 checkpoint pins the admitted inputs, offered references and final
    state, not the evaluator binary or an independent history of every result.
    """
    validate_target(owner, job_id, request_sha256)
    if not isinstance(checkpoint_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", checkpoint_sha256
    ):
        raise ValueError("invalid replay checkpoint pin")
    with connect() as conn:
        _check_connection(conn, read_only=True)
        job = _target(conn, owner, job_id, request_sha256)
        if (
            job.status != "completed"
            or job.completed_cuts != job.total_cuts
            or job.checkpoint_sha256 != checkpoint_sha256
        ):
            raise ValueError("completed replay with exact checkpoint required")
        checkpoint = replay_jobs.completed_result(conn, owner, job_id)
        if (
            checkpoint is None
            or checkpoint.sha256 != checkpoint_sha256
            or sha256(checkpoint.canonical_json.encode("utf-8")).hexdigest() != checkpoint_sha256
        ):
            raise ValueError("completed replay checkpoint mismatch")
        # The full original input remains necessary: even rows after the last
        # virtual cut are bound by the request SHA, though not by the S17 receipt.
        row = conn.execute(
            """SELECT request_bytes FROM ops.synthetic_replay_jobs
                WHERE id=%s AND owner_ref=%s AND status='completed'
                AND request_sha256=%s AND checkpoint_sha256=%s
                AND completed_cuts=total_cuts AND total_cuts=%s""",
            (job_id, owner, request_sha256, checkpoint_sha256, job.total_cuts),
        ).fetchone()
        if row is None:
            raise ValueError("completed replay changed")
        request = decode_replay_job_request(bytes(row[0]), request_sha256)
        if len(request.cutoffs) != job.total_cuts or request.cutoffs != checkpoint.cutoffs:
            raise ValueError("completed replay cut schedule mismatch")
        frames = replay_workflow_conditions(
            request.graph,
            series_id=request.series_id,
            source_id=request.source_id,
            event_key=request.event_key,
            rows=request.rows,
            cutoffs=request.cutoffs,
        )
        # Re-check the parts of the full receipt represented by the frames.
        # We do not accept any stored state or offer as input to this evaluator.
        receipt = json.loads(checkpoint.canonical_json)
        if (
            tuple(frame.cutoff for frame in frames) != checkpoint.cutoffs
            or [frame.observation_id for frame in frames] != receipt["offered_refs"]
            or frames[-1].result.state.model_dump(mode="json") != receipt["state"]
        ):
            raise ValueError("aggregate replay differs from verified checkpoint")

        terminal = tuple(
            node.node_id for node in request.graph.nodes if node.node_type == "condition_result"
        )
        if not terminal:
            raise ValueError("condition results required")
        truth_counts = {truth.value: 0 for truth in Truth}
        offered = source_ok = 0
        for frame in frames:
            offered += int(frame.observation_id is not None)
            source_ok += int(frame.result.source_quality_ok)
            for node_id in terminal:
                node = frame.result.nodes.get(node_id)
                if node is None:
                    raise ValueError("missing replay condition result")
                truth_counts[node.effective.value] += 1

        cut_count = len(frames)
        report = {
            "format_version": FORMAT,
            "scope": SCOPE,
            "external_order_allowed": False,
            "request_sha256": request_sha256,
            "checkpoint_sha256": checkpoint_sha256,
            "cut_count": cut_count,
            "condition_result_count": len(terminal),
            "offered_cut_count": offered,
            "missing_offer_cut_count": cut_count - offered,
            "source_quality_ok_cut_count": source_ok,
            "source_quality_not_ok_cut_count": cut_count - source_ok,
            "effective_truth_counts": truth_counts,
            "definite_support_count": truth_counts["TRUE"] + truth_counts["FALSE"],
        }
        report_sha256 = sha256(_canonical(report)).hexdigest()
        body = _canonical({"report": report, "report_sha256": report_sha256})
    # Never print data from an unacknowledged database transaction.
    return body
