"""Allow a full canonical URL hash for bounded discovery revision rotation."""

from alembic import op

revision = "0076_document_revision_cursor"
down_revision = "0075_nq_delayed_reference"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one()
    if db not in ("autoaxe_market", "autoaxe_dev", "autoaxe_test"):
        return
    name = "official_document_scan_cursor_last_scope_check"
    op.drop_constraint(name, "official_document_scan_cursor", schema="ops", type_="check")
    op.create_check_constraint(
        name,
        "official_document_scan_cursor",
        "length(last_scope) BETWEEN 1 AND 16 OR "
        "(source_id IN ('fed','boe','ecb','nvda_ir') "
        "AND last_scope ~ '^revision:[a-f0-9]{64}$')",
        schema="ops",
    )


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
