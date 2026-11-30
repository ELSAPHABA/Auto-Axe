"""Reference-only checkpoints for the independent scalar Interrupt ledger."""

from alembic import op

revision = "0058_scalar_interrupt_anchors"
down_revision = "0057_scalar_interrupt_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.committed_scalar_interrupt_history
          DROP CONSTRAINT committed_scalar_interrupt_history_ordinal_check,
          ADD CONSTRAINT committed_scalar_interrupt_history_ordinal_check
            CHECK(ordinal BETWEEN 1 AND 65536);
        CREATE TABLE workflow.committed_scalar_interrupt_anchors (
          run_id text NOT NULL,
          stop_id text NOT NULL,
          ordinal integer NOT NULL CHECK(ordinal BETWEEN 1 AND 65536),
          anchor jsonb NOT NULL CHECK(jsonb_typeof(anchor)='object'),
          anchor_hash text NOT NULL CHECK(anchor_hash ~ '^[0-9a-f]{64}$'),
          PRIMARY KEY(run_id,stop_id,ordinal),
          FOREIGN KEY(run_id,stop_id,ordinal)
            REFERENCES workflow.committed_scalar_interrupt_history(run_id,stop_id,ordinal)
        );
        GRANT SELECT,INSERT ON workflow.committed_scalar_interrupt_anchors
          TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_scalar_interrupt_anchors TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
