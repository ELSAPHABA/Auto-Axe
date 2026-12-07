"""Run-local evidence of *already evaluated* publisher-backed Interrupt receipts.

The cursor is a run-local Interrupt receipt ordinal, never a global Market
publisher cursor. No reference-only inbox row becomes a processed workflow.
"""

from alembic import op

revision = "0070_publisher_processing"
down_revision = "0069_publisher_delivery"
branch_labels = None
depends_on = None

CONSUMER = "phase3-market-observation-reference"


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute(f"""
        CREATE TABLE workflow.publisher_workflow_checkpoint (
          consumer text NOT NULL CHECK(consumer='{CONSUMER}'),
          run_id text NOT NULL REFERENCES workflow.committed_interrupt_enrollments(run_id),
          processed_receipt_ordinal integer NOT NULL DEFAULT 0
            CHECK(processed_receipt_ordinal BETWEEN 0 AND 65536),
          updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
          PRIMARY KEY(consumer,run_id)
        );
        CREATE TABLE workflow.publisher_workflow_completions (
          consumer text NOT NULL CHECK(consumer='{CONSUMER}'),
          run_id text NOT NULL,
          receipt_ordinal integer NOT NULL CHECK(receipt_ordinal BETWEEN 1 AND 65536),
          publisher_ordinal bigint NOT NULL CHECK(publisher_ordinal>0),
          event_id uuid NOT NULL,
          reference_receipt_hash char(64) NOT NULL
            CHECK(reference_receipt_hash ~ '^[0-9a-f]{{64}}$'),
          workflow_receipt_hash char(64) NOT NULL
            CHECK(workflow_receipt_hash ~ '^[0-9a-f]{{64}}$'),
          outcome_hash char(64) NOT NULL CHECK(outcome_hash ~ '^[0-9a-f]{{64}}$'),
          enrollment_hash char(64) NOT NULL CHECK(enrollment_hash ~ '^[0-9a-f]{{64}}$'),
          completion_hash char(64) NOT NULL CHECK(completion_hash ~ '^[0-9a-f]{{64}}$'),
          result text NOT NULL CHECK(result IN ('clear','uncertain','stopped')),
          completed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
          PRIMARY KEY(consumer,run_id,receipt_ordinal),
          UNIQUE(run_id,publisher_ordinal),
          UNIQUE(run_id,event_id),
          FOREIGN KEY(consumer,run_id)
            REFERENCES workflow.publisher_workflow_checkpoint(consumer,run_id),
          FOREIGN KEY(consumer,publisher_ordinal)
            REFERENCES workflow.publisher_reference_inbox(consumer,ordinal),
          FOREIGN KEY(run_id,receipt_ordinal)
            REFERENCES workflow.committed_interrupt_receipt_outcomes(run_id,ordinal)
        );
        GRANT SELECT,INSERT ON workflow.publisher_workflow_completions
          TO autoaxe_dry_run_runtime;
        GRANT SELECT,INSERT,UPDATE ON workflow.publisher_workflow_checkpoint
          TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.publisher_workflow_completions,
          workflow.publisher_workflow_checkpoint TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
