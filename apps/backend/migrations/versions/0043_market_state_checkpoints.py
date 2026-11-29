"""Recognize state anchors without rewriting existing reset anchors."""

from alembic import op

revision = "0043_market_state_checkpoints"
down_revision = "0042_market_ingress_anchors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.market_ingress_anchors
          ADD CONSTRAINT market_ingress_anchor_kind_check CHECK(
            (NOT (anchor ? 'kind') AND NOT (anchor ? 'reference_state')) OR
            (anchor->>'kind' IS NOT DISTINCT FROM 'state'
              AND jsonb_typeof(anchor->'reference_state') IS NOT DISTINCT FROM 'object')
          );
        ALTER TABLE workflow.market_ingress_polls
          DROP CONSTRAINT market_ingress_poll_result_check,
          ADD CONSTRAINT market_ingress_poll_result_check CHECK(
            (kind='ingress' AND result IN ('idle','received')) OR
            (kind='event' AND result IN
              ('idle','evaluated','waiting_ingress','waiting_checkpoint','checkpointed')) OR
            (kind='clock' AND result IN ('idle','clocked','waiting_checkpoint','checkpointed'))
          );
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
