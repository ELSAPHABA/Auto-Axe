"""Immutable reference frames for the committed condition evaluator."""

from alembic import op

revision = "0039_market_ingress_evaluation"
down_revision = "0038_workflow_market_ingress"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        CREATE TABLE workflow.market_ingress_evaluations (
          run_id text NOT NULL REFERENCES workflow.market_ingress_runs,
          ordinal bigint NOT NULL CHECK(ordinal BETWEEN 1 AND 32),
          as_of timestamptz NOT NULL,
          frame jsonb NOT NULL CHECK(jsonb_typeof(frame)='object'),
          frame_hash char(64) NOT NULL CHECK(frame_hash ~ '^[0-9a-f]{64}$'),
          result_hash char(64) NOT NULL CHECK(result_hash ~ '^[0-9a-f]{64}$'),
          projection jsonb NOT NULL CHECK(jsonb_typeof(projection)='object'),
          PRIMARY KEY(run_id,ordinal),
          UNIQUE(run_id,as_of)
        );
        GRANT SELECT,INSERT ON workflow.market_ingress_evaluations TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.market_ingress_evaluations TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
