"""Prospective Run-local publisher genesis boundary, never a historical replay."""

from alembic import op

revision = "0071_publisher_capture_anchor"
down_revision = "0070_publisher_processing"
branch_labels = None
depends_on = None

CONSUMER = "phase3-market-observation-reference"


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute(f"""
        CREATE TABLE workflow.publisher_capture_anchors (
          run_id text PRIMARY KEY REFERENCES workflow.committed_interrupt_enrollments(run_id),
          consumer text NOT NULL CHECK(consumer='{CONSUMER}'),
          start_publisher_ordinal bigint NOT NULL CHECK(start_publisher_ordinal>=0),
          seed_series_id text NOT NULL,
          seed_series_version bigint NOT NULL CHECK(seed_series_version>0),
          seed_event_id uuid NOT NULL,
          seed_envelope_hash char(64) NOT NULL
            CHECK(seed_envelope_hash ~ '^[0-9a-f]{{64}}$'),
          enrollment_hash char(64) NOT NULL
            CHECK(enrollment_hash ~ '^[0-9a-f]{{64}}$'),
          anchor_hash char(64) NOT NULL CHECK(anchor_hash ~ '^[0-9a-f]{{64}}$'),
          created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        );
        GRANT SELECT,INSERT ON workflow.publisher_capture_anchors
          TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.publisher_capture_anchors
          TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
