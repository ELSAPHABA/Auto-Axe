"""Independent reference-only scalar Interrupt history."""

from alembic import op

revision = "0057_scalar_interrupt_history"
down_revision = "0056_action_empty_refresh"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        CREATE TABLE workflow.committed_scalar_interrupt_history (
          run_id text NOT NULL REFERENCES workflow.committed_mixed_workers(run_id),
          stop_id text NOT NULL,
          ordinal integer NOT NULL CHECK(ordinal BETWEEN 1 AND 64),
          as_of timestamptz NOT NULL,
          frame jsonb NOT NULL CHECK(jsonb_typeof(frame)='object'),
          frame_hash text NOT NULL CHECK(frame_hash ~ '^[0-9a-f]{64}$'),
          result_hash text NOT NULL CHECK(result_hash ~ '^[0-9a-f]{64}$'),
          PRIMARY KEY(run_id,stop_id,ordinal),
          UNIQUE(run_id,stop_id,as_of)
        );
        GRANT SELECT,INSERT ON workflow.committed_scalar_interrupt_history
          TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_scalar_interrupt_history TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
