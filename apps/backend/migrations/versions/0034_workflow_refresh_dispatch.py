"""Capture admission audit and bounded wait for shared market polling jobs."""

from alembic import op

revision = "0034_workflow_refresh_dispatch"
down_revision = "0033_workflow_market_capture"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one()
    if db == "autoaxe_market":
        op.execute("""
            CREATE TABLE ops.workflow_refresh_admissions (
              request_hash text PRIMARY KEY CHECK(request_hash ~ '^[0-9a-f]{64}$'),
              receipt jsonb NOT NULL CHECK(jsonb_typeof(receipt)='object'),
              created_at timestamptz NOT NULL DEFAULT clock_timestamp()
            );
            GRANT SELECT,INSERT ON ops.workflow_refresh_admissions TO autoaxe_market_runtime;
        """)
    if db != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.market_captures ADD COLUMN available_at timestamptz
            NOT NULL DEFAULT clock_timestamp();
        ALTER TABLE workflow.market_captures ADD COLUMN refresh_requested boolean
            NOT NULL DEFAULT false;
        GRANT UPDATE(available_at) ON workflow.market_captures TO autoaxe_dry_run_runtime;
        CREATE TABLE workflow.market_capture_dispatches (
          run_id text NOT NULL, request_id text NOT NULL, series_id text NOT NULL,
          source_id text NOT NULL, permission_version integer NOT NULL,
          mapping_version integer NOT NULL,
          decision text NOT NULL CHECK(decision IN ('scheduled','coalesced','blocked','cadence')),
          job_id uuid, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
          PRIMARY KEY(run_id,request_id,series_id),
          FOREIGN KEY(run_id,request_id) REFERENCES workflow.market_captures,
          CHECK((decision IN ('scheduled','coalesced'))=(job_id IS NOT NULL))
        );
        GRANT SELECT,INSERT ON workflow.market_capture_dispatches TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.market_capture_dispatches TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
