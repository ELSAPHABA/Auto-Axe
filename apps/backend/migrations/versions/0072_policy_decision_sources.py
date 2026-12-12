"""Extend existing review/inbox source constraints without rewriting records."""

from alembic import op

revision = "0072_policy_decision_sources"
down_revision = "0071_publisher_capture_anchor"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one()
    if db not in ("autoaxe_market", "autoaxe_dev", "autoaxe_test"):
        return
    for table in (
        "official_document_reviews",
        "official_document_inbox",
        "official_document_scan_cursor",
    ):
        constraint = table + "_source_id_check"
        op.drop_constraint(constraint, table, schema="ops", type_="check")
        op.create_check_constraint(
            constraint, table, "source_id IN ('boj','sec_edgar','fed','boe','ecb')", schema="ops"
        )


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
