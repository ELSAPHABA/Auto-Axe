"""Bounded immutable reference-only group condition history."""

from alembic import op

revision = "0046_committed_group_sequence"
down_revision = "0045_equity_regular_price"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        CREATE TABLE workflow.committed_group_history (
          run_id text NOT NULL REFERENCES workflow.runs(run_id),
          request_id text NOT NULL,
          ordinal integer NOT NULL CHECK(ordinal BETWEEN 1 AND 32),
          auth_version bigint NOT NULL,
          as_of timestamptz NOT NULL,
          frame jsonb NOT NULL CHECK(jsonb_typeof(frame)='object'),
          frame_hash text NOT NULL CHECK(frame_hash ~ '^[0-9a-f]{64}$'),
          result_hash text NOT NULL CHECK(result_hash ~ '^[0-9a-f]{64}$'),
          PRIMARY KEY(run_id,ordinal), UNIQUE(run_id,request_id), UNIQUE(run_id,as_of)
        );
        GRANT SELECT,INSERT ON workflow.committed_group_history TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_group_history TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
