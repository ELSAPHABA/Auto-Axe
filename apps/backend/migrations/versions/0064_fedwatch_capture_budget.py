"""Bound FedWatch collection starts across the preceding 24 hours."""

from alembic import op

revision = "0064_fedwatch_capture_budget"
down_revision = "0063_interrupt_receipts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() not in (
        "autoaxe_market",
        "autoaxe_dev",
        "autoaxe_test",
    ):
        return
    op.execute("""
        CREATE TABLE ops.fedwatch_capture_starts (
          id uuid PRIMARY KEY,
          job_id uuid NOT NULL REFERENCES ops.scrape_jobs(id),
          started_at timestamptz NOT NULL DEFAULT clock_timestamp()
        );
        CREATE INDEX fedwatch_capture_starts_at
          ON ops.fedwatch_capture_starts(started_at);
    """)
    db = op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one()
    if db == "autoaxe_market":
        op.execute("GRANT SELECT,INSERT ON ops.fedwatch_capture_starts TO autoaxe_market_runtime")
        op.execute("GRANT SELECT ON ops.fedwatch_capture_starts TO autoaxe_market_read")


def downgrade() -> None:
    raise RuntimeError("restore a database backup to downgrade")
