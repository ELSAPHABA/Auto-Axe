"""Register distinct Yahoo VIX history fallback without modifying old series."""

from alembic import op

revision = "0066_vix_history"
down_revision = "0065_dram_usd_module"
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
        INSERT INTO catalog.series
        SELECT 'VIX_YAHOO_HISTORY','VIX',source_id,instrument_id,unit,
               'snapshot',10,priority,1
        FROM catalog.series WHERE series_id='VIX_YAHOO_WS'
        ON CONFLICT DO NOTHING;
        INSERT INTO catalog.instrument_mappings
        SELECT 'VIX_YAHOO_HISTORY',1,definition || jsonb_build_object(
          'id','VIX_YAHOO_HISTORY','interval','snapshot','ttl',10)
        FROM catalog.instrument_mappings WHERE series_id='VIX_YAHOO_WS'
          AND mapping_version=1
        ON CONFLICT DO NOTHING;
    """)


def downgrade() -> None:
    raise RuntimeError("restore a database backup to downgrade")
