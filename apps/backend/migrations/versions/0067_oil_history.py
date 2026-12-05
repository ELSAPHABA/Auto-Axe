"""Register separate oil chart series, without granting rights."""

from alembic import op

revision = "0067_oil_history"
down_revision = "0066_vix_history"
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
        SELECT replace(series_id,'_WS','_HISTORY'),
               replace(indicator_id,'_WS','_HISTORY'),source_id,instrument_id,unit,
               'snapshot',10,priority,1
        FROM catalog.series
        WHERE series_id IN ('WTI_YAHOO_FUTURES_WS','BRENT_YAHOO_FUTURES_WS')
        ON CONFLICT DO NOTHING;
        INSERT INTO catalog.instrument_mappings
        SELECT replace(series_id,'_WS','_HISTORY'),1,definition || jsonb_build_object(
          'id',replace(series_id,'_WS','_HISTORY'),
          'indicator_id',replace(series_id,'_WS','_HISTORY'),
          'interval','snapshot','ttl',10)
        FROM catalog.instrument_mappings WHERE series_id IN
          ('WTI_YAHOO_FUTURES_WS','BRENT_YAHOO_FUTURES_WS') AND mapping_version=1
        ON CONFLICT DO NOTHING;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
