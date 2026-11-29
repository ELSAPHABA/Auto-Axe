"""Durable, reference-only market capture requests; no market values in mode DB."""

from alembic import op

revision = "0033_workflow_market_capture"
down_revision = "0032_workflow_lifecycle"
branch_labels = None
depends_on = None

DRY = """
CREATE TABLE workflow.market_captures (
 run_id text NOT NULL REFERENCES workflow.runs,
 request_id text NOT NULL,
 auth_version bigint NOT NULL,
 evaluation_seq bigint NOT NULL CHECK(evaluation_seq>=0),
 reset_epoch bigint NOT NULL CHECK(reset_epoch>=0),
 requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 deadline_at timestamptz NOT NULL,
 status text NOT NULL CHECK(status IN ('queued','leased','captured','rejected','canceled')),
 fence bigint NOT NULL DEFAULT 0 CHECK(fence>=0),
 lease_owner text, lease_until timestamptz,
 finished_at timestamptz, reason text,
 PRIMARY KEY(run_id,request_id),
 CHECK(deadline_at>requested_at),
 CHECK((status='leased')=(lease_owner IS NOT NULL AND lease_until IS NOT NULL)),
 CHECK((status IN ('captured','rejected','canceled'))=(finished_at IS NOT NULL))
);
CREATE UNIQUE INDEX market_capture_one_open ON workflow.market_captures(run_id)
 WHERE status IN ('queued','leased');
CREATE INDEX market_capture_due ON workflow.market_captures(requested_at,run_id,request_id)
 WHERE status IN ('queued','leased');
CREATE TABLE workflow.market_capture_refs (
 run_id text NOT NULL, request_id text NOT NULL,
 captured_at timestamptz NOT NULL,
 snapshot_hash text NOT NULL CHECK(snapshot_hash ~ '^[0-9a-f]{64}$'),
 manifest_hash text NOT NULL CHECK(manifest_hash ~ '^[0-9a-f]{64}$'),
 manifest jsonb NOT NULL CHECK(jsonb_typeof(manifest)='object'),
 PRIMARY KEY(run_id,request_id),
 FOREIGN KEY(run_id,request_id) REFERENCES workflow.market_captures
);
GRANT SELECT,INSERT ON workflow.market_captures,workflow.market_capture_refs
 TO autoaxe_dry_run_runtime;
GRANT UPDATE(status,fence,lease_owner,lease_until,finished_at,reason)
 ON workflow.market_captures TO autoaxe_dry_run_runtime;
GRANT SELECT ON workflow.market_captures,workflow.market_capture_refs TO autoaxe_dry_run_read;
"""


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() == "autoaxe_dry_run":
        op.execute(DRY)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
