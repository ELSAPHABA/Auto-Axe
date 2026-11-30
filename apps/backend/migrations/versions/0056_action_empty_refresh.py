"""Permit an action-only fresh-snapshot barrier without a collection target."""

from alembic import op

revision = "0056_action_empty_refresh"
down_revision = "0055_group_refresh_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.committed_mixed_refresh
          DROP CONSTRAINT committed_mixed_refresh_targets_check,
          ADD CONSTRAINT committed_mixed_refresh_targets_check
            CHECK(cardinality(targets) BETWEEN 0 AND 96);
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
