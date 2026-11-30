"""Bind new action enrollments to their independent Stop journal origins."""

from alembic import op

revision = "0060_interrupt_enrollment"
down_revision = "0059_mixed_refresh_witnesses"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.committed_mixed_workers
          ADD COLUMN interrupt_baseline_required boolean NOT NULL DEFAULT false;
        CREATE TABLE workflow.committed_interrupt_enrollments (
          run_id text PRIMARY KEY REFERENCES workflow.committed_mixed_workers(run_id),
          proof jsonb NOT NULL CHECK(jsonb_typeof(proof)='object'),
          proof_hash text NOT NULL CHECK(proof_hash ~ '^[0-9a-f]{64}$')
        );
        GRANT SELECT,INSERT ON workflow.committed_interrupt_enrollments
          TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_interrupt_enrollments TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
