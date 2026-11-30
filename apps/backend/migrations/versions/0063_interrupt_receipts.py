"""Durable observed Interrupt vectors and their ordered consumption."""

from alembic import op

revision = "0063_interrupt_receipts"
down_revision = "0062_collection_attribution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        CREATE TABLE workflow.committed_interrupt_receipts (
          run_id text NOT NULL REFERENCES workflow.committed_interrupt_enrollments(run_id),
          ordinal integer NOT NULL CHECK(ordinal BETWEEN 1 AND 65536),
          as_of timestamptz NOT NULL,
          receipt jsonb NOT NULL CHECK(jsonb_typeof(receipt)='object'),
          receipt_hash text NOT NULL CHECK(receipt_hash ~ '^[0-9a-f]{64}$'),
          PRIMARY KEY(run_id,ordinal),
          UNIQUE(run_id,as_of)
        );
        CREATE TABLE workflow.committed_interrupt_receipt_outcomes (
          run_id text NOT NULL,
          ordinal integer NOT NULL,
          outcome jsonb NOT NULL CHECK(jsonb_typeof(outcome)='object'),
          outcome_hash text NOT NULL CHECK(outcome_hash ~ '^[0-9a-f]{64}$'),
          PRIMARY KEY(run_id,ordinal),
          FOREIGN KEY(run_id,ordinal)
            REFERENCES workflow.committed_interrupt_receipts(run_id,ordinal)
        );
        GRANT SELECT,INSERT ON workflow.committed_interrupt_receipts,
          workflow.committed_interrupt_receipt_outcomes TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_interrupt_receipts,
          workflow.committed_interrupt_receipt_outcomes TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
