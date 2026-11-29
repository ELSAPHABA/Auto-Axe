"""Bounded group replay with immutable reference-only state anchors."""

from alembic import op

revision = "0047_committed_group_anchors"
down_revision = "0046_committed_group_sequence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.committed_group_history
          DROP CONSTRAINT committed_group_history_ordinal_check,
          ADD CONSTRAINT committed_group_history_ordinal_check
            CHECK(ordinal BETWEEN 1 AND 65536);
        CREATE TABLE workflow.committed_group_anchors (
          run_id text NOT NULL,
          ordinal integer NOT NULL,
          anchor jsonb NOT NULL CHECK(jsonb_typeof(anchor)='object'),
          anchor_hash text NOT NULL CHECK(anchor_hash ~ '^[0-9a-f]{64}$'),
          PRIMARY KEY(run_id,ordinal),
          FOREIGN KEY(run_id,ordinal) REFERENCES workflow.committed_group_history(run_id,ordinal)
        );
        GRANT SELECT,INSERT ON workflow.committed_group_anchors TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_group_anchors TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
