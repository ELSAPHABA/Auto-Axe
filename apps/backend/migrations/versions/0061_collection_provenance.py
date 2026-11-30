"""Complete reference-only provenance of a successful collection job."""

from alembic import op

revision = "0061_collection_provenance"
down_revision = "0060_interrupt_enrollment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_market":
        return
    op.execute("""
        CREATE TABLE market.workflow_collection_results (
          job_id uuid PRIMARY KEY REFERENCES ops.jobs(id),
          proof jsonb NOT NULL CHECK(jsonb_typeof(proof)='object'),
          proof_hash text NOT NULL CHECK(proof_hash ~ '^[0-9a-f]{64}$')
        );
        GRANT SELECT,INSERT ON market.workflow_collection_results TO autoaxe_market_runtime;
        GRANT SELECT ON market.workflow_collection_results TO autoaxe_market_read;
        GRANT SELECT ON market.workflow_observation_events TO autoaxe_market_runtime;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
