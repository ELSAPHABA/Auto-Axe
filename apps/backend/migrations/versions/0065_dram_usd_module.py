"""Apply user-configured USD/module without rewriting prior mapping history."""

from alembic import op

revision = "0065_dram_usd_module"
down_revision = "0064_fedwatch_capture_budget"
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
        DO $$
        BEGIN
          IF EXISTS (
            SELECT 1 FROM market.observations
            WHERE series_id IN ('DRAM_DDR5_UDIMM_AUTO','DRAM_DDR5_RDIMM_AUTO')
          ) THEN
            RAISE EXCEPTION 'Review existing DRAM observations before changing unit';
          END IF;
        END $$;
        INSERT INTO catalog.instrument_mappings(series_id,mapping_version,definition)
          SELECT m.series_id,2,m.definition || jsonb_build_object(
            'unit','USD/module','currency','USD','mapping_version',2)
          FROM catalog.instrument_mappings m
          JOIN catalog.series s USING(series_id)
          WHERE s.source_id='dramexchange' AND s.mapping_version=1
            AND m.mapping_version=1
            AND m.series_id IN ('DRAM_DDR5_UDIMM_AUTO','DRAM_DDR5_RDIMM_AUTO');
        UPDATE catalog.instruments i SET currency='USD'
          FROM catalog.series s
          WHERE i.instrument_id=s.instrument_id AND s.source_id='dramexchange'
            AND s.series_id IN ('DRAM_DDR5_UDIMM_AUTO','DRAM_DDR5_RDIMM_AUTO');
        UPDATE catalog.series SET unit='USD/module',mapping_version=2
          WHERE source_id='dramexchange' AND mapping_version=1
            AND series_id IN ('DRAM_DDR5_UDIMM_AUTO','DRAM_DDR5_RDIMM_AUTO');
    """)


def downgrade() -> None:
    raise RuntimeError("restore a database backup to downgrade")
