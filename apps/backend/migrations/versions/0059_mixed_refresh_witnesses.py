"""Append-only observed snapshots behind a mixed refresh barrier."""

from alembic import op

revision = "0059_mixed_refresh_witnesses"
down_revision = "0058_scalar_interrupt_anchors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        CREATE TABLE workflow.committed_mixed_refresh_witnesses (
          run_id text NOT NULL,
          generation text NOT NULL,
          ordinal integer NOT NULL CHECK(ordinal BETWEEN 1 AND 33),
          as_of timestamptz NOT NULL,
          frame jsonb NOT NULL CHECK(jsonb_typeof(frame)='object'),
          frame_hash text NOT NULL CHECK(frame_hash ~ '^[0-9a-f]{64}$'),
          PRIMARY KEY(run_id,generation,ordinal),
          FOREIGN KEY(run_id,generation)
            REFERENCES workflow.committed_mixed_refresh(run_id,generation)
        );
        GRANT SELECT,INSERT ON workflow.committed_mixed_refresh_witnesses
          TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_mixed_refresh_witnesses TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
