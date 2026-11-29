"""Track successful poll continuity for committed evaluation admission."""

from alembic import op

revision = "0044_market_readiness_barrier"
down_revision = "0043_market_state_checkpoints"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.market_ingress_polls
          ADD COLUMN continuity_since timestamptz,
          ADD CONSTRAINT market_ingress_poll_continuity_check
            CHECK(continuity_since IS NULL OR continuity_since<=checked_at),
          DROP CONSTRAINT market_ingress_poll_result_check,
          ADD CONSTRAINT market_ingress_poll_result_check CHECK(
            (kind='ingress' AND result IN ('idle','received')) OR
            (kind='event' AND result IN ('idle','evaluated','waiting_ingress',
              'waiting_checkpoint','checkpointed','waiting_ingress_poll',
              'waiting_clock_poll','waiting_clock_recovery','waiting_ingress_snapshot')) OR
            (kind='clock' AND result IN ('idle','clocked','waiting_checkpoint','checkpointed'))
          );
        GRANT UPDATE(continuity_since) ON workflow.market_ingress_polls
          TO autoaxe_dry_run_runtime;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
