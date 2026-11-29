"""Durable fixture evaluation inbox, committed input and fenced delivery."""

from alembic import op

revision = "0031_workflow_inbox"
down_revision = "0030_workflow_clock"
branch_labels = None
depends_on = None

DRY = """
CREATE TABLE workflow.event_inbox (
 run_id text NOT NULL REFERENCES workflow.runs,
 event_id text NOT NULL,
 ordinal bigint NOT NULL CHECK(ordinal>0),
 auth_version bigint NOT NULL CHECK(auth_version>0),
 input_hash char(64) NOT NULL,
 input jsonb NOT NULL,
 evaluation_at timestamptz NOT NULL,
 queued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 status text NOT NULL CHECK(status IN ('queued','leased','committed','rejected','canceled')),
 fence bigint NOT NULL DEFAULT 0 CHECK(fence>=0),
 lease_owner text,
 lease_until timestamptz,
 finished_at timestamptz,
 evaluation_seq bigint,
 reason text,
 PRIMARY KEY(run_id,event_id),
 UNIQUE(run_id,ordinal),
 FOREIGN KEY(run_id,evaluation_seq) REFERENCES workflow.evaluations(run_id,evaluation_seq),
 CHECK((status='leased')=(lease_owner IS NOT NULL)),
 CHECK((lease_owner IS NULL)=(lease_until IS NULL)),
 CHECK((status IN ('committed','rejected','canceled'))=(finished_at IS NOT NULL)),
 CHECK((status='committed')=(evaluation_seq IS NOT NULL)),
 CHECK((status IN ('rejected','canceled'))=(reason IS NOT NULL))
);
CREATE INDEX inbox_open ON workflow.event_inbox(run_id,ordinal)
 WHERE status IN ('queued','leased');
CREATE INDEX inbox_due ON workflow.event_inbox(queued_at,run_id,ordinal)
 WHERE status IN ('queued','leased');
GRANT SELECT,INSERT ON workflow.event_inbox TO autoaxe_dry_run_runtime;
GRANT UPDATE(status,fence,lease_owner,lease_until,finished_at,evaluation_seq,reason)
 ON workflow.event_inbox TO autoaxe_dry_run_runtime;
GRANT SELECT ON workflow.event_inbox TO autoaxe_dry_run_read;
CREATE TABLE workflow.worker_pool (
 kind text PRIMARY KEY CHECK(kind IN ('clock','inbox')),
 last_poll_at timestamptz NOT NULL,
 healthy_until timestamptz NOT NULL CHECK(healthy_until>last_poll_at)
);
GRANT SELECT,INSERT,UPDATE ON workflow.worker_pool TO autoaxe_dry_run_runtime;
GRANT SELECT ON workflow.worker_pool TO autoaxe_dry_run_read;
"""


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() == "autoaxe_dry_run":
        op.execute(DRY)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
