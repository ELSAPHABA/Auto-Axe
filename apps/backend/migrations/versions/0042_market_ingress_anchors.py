"""Immutable reset anchors; retain all historical frames and receipts."""

from alembic import op

revision = "0042_market_ingress_anchors"
down_revision = "0041_market_ingress_monitor"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.market_ingress_evaluations
          DROP CONSTRAINT market_ingress_evaluations_ordinal_check,
          ADD CONSTRAINT market_ingress_evaluations_ordinal_check
            CHECK(ordinal BETWEEN 1 AND 65536);
        CREATE TABLE workflow.market_ingress_anchors (
          run_id text NOT NULL,
          ordinal bigint NOT NULL,
          anchor jsonb NOT NULL CHECK(jsonb_typeof(anchor)='object'),
          anchor_hash char(64) NOT NULL CHECK(anchor_hash ~ '^[0-9a-f]{64}$'),
          PRIMARY KEY(run_id,ordinal),
          FOREIGN KEY(run_id,ordinal)
            REFERENCES workflow.market_ingress_evaluations(run_id,ordinal)
        );
        GRANT SELECT,INSERT ON workflow.market_ingress_anchors TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.market_ingress_anchors TO autoaxe_dry_run_read;
        DO $$
        DECLARE old_name text;
        BEGIN
          SELECT conname INTO STRICT old_name FROM pg_constraint
            WHERE conrelid='workflow.market_ingress_polls'::regclass
              AND contype='c' AND pg_get_constraintdef(oid) LIKE '%waiting_ingress%';
          EXECUTE format('ALTER TABLE workflow.market_ingress_polls DROP CONSTRAINT %I',old_name);
        END $$;
        ALTER TABLE workflow.market_ingress_polls ADD CONSTRAINT market_ingress_poll_result_check
          CHECK(
            (kind='ingress' AND result IN ('idle','received')) OR
            (kind='event' AND result IN
              ('idle','evaluated','waiting_ingress','waiting_checkpoint')) OR
            (kind='clock' AND result IN ('idle','clocked','waiting_checkpoint'))
          );
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
