"""Explicitly enrolled DRY_RUN clock schedules, durable lease and fencing."""

from alembic import op

revision = "0030_workflow_clock"
down_revision = "0029_workflow_cycles"
branch_labels = None
depends_on = None

DRY = """
CREATE TABLE workflow.clock_schedules (
 run_id text PRIMARY KEY REFERENCES workflow.runs,
 auth_version bigint NOT NULL CHECK(auth_version>0),
 status text NOT NULL CHECK(status IN ('active','failed','stopped')),
 next_due timestamptz,
 fence bigint NOT NULL DEFAULT 0 CHECK(fence>=0),
 lease_owner text,
 lease_until timestamptz,
 reason text,
 last_tick timestamptz,
 CHECK((lease_owner IS NULL)=(lease_until IS NULL)),
 CHECK((status='active')=(next_due IS NOT NULL)),
 CHECK(status='active' OR lease_owner IS NULL)
);
CREATE INDEX clock_due ON workflow.clock_schedules(next_due,run_id)
 WHERE status='active';
GRANT SELECT,INSERT,UPDATE ON workflow.clock_schedules TO autoaxe_dry_run_runtime;
GRANT SELECT ON workflow.clock_schedules TO autoaxe_dry_run_read;
"""


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() == "autoaxe_dry_run":
        op.execute(DRY)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
