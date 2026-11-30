"""Read-only verification of the admitted collection job during ingress replay."""

from alembic import op

revision = "0062_collection_attribution"
down_revision = "0061_collection_provenance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() == "autoaxe_market":
        op.execute("GRANT SELECT ON ops.workflow_refresh_admissions TO autoaxe_market_read")


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
