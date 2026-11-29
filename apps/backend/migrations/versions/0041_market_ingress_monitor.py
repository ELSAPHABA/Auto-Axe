"""Run-scoped last successful poll evidence for committed monitoring."""

from alembic import op

revision = "0041_market_ingress_monitor"
down_revision = "0040_market_ingress_clock"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        CREATE TABLE workflow.market_ingress_polls (
          run_id text NOT NULL REFERENCES workflow.market_ingress_runs,
          kind text NOT NULL CHECK(kind IN ('ingress','event','clock')),
          checked_at timestamptz NOT NULL,
          result text NOT NULL CHECK(
            (kind='ingress' AND result IN ('idle','received')) OR
            (kind='event' AND result IN ('idle','evaluated','waiting_ingress')) OR
            (kind='clock' AND result IN ('idle','clocked'))
          ),
          source_heads jsonb NOT NULL CHECK(jsonb_typeof(source_heads)='object'),
          CHECK(kind='ingress' OR source_heads='{}'::jsonb),
          PRIMARY KEY(run_id,kind)
        );
        GRANT SELECT,INSERT ON workflow.market_ingress_polls TO autoaxe_dry_run_runtime;
        GRANT UPDATE(checked_at,result,source_heads) ON workflow.market_ingress_polls
          TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.market_ingress_polls TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
