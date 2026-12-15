"""Expose only a derived SEIBro adapter-evidence validity flag to market readers."""

from alembic import op

revision = "0077_seibro_adapter_evidence"
down_revision = "0076_document_revision_cursor"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one()
    if db not in ("autoaxe_market", "autoaxe_dev", "autoaxe_test"):
        return
    op.execute("""
        ALTER TABLE ops.seibro_adapter_grants
        ADD COLUMN evidence_present boolean GENERATED ALWAYS AS
            (COALESCE(evidence_ref ~ '[^[:space:]]', false)) STORED
    """)
    op.execute(f"GRANT SELECT(evidence_present) ON ops.seibro_adapter_grants TO {db}_read")


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
