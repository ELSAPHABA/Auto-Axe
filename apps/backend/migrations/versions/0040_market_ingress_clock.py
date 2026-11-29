"""Reserve bounded clock-only frames without rewriting legacy event frames."""

from alembic import op

revision = "0040_market_ingress_clock"
down_revision = "0039_market_ingress_evaluation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.market_ingress_evaluations
          DROP CONSTRAINT market_ingress_evaluations_ordinal_check,
          ADD CONSTRAINT market_ingress_evaluations_ordinal_check
            CHECK(ordinal BETWEEN 1 AND 64);
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
