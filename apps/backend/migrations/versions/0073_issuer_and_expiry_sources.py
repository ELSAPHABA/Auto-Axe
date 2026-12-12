"""Independent unverified NVDA IR and Cboe expiry sources, additive evidence."""

from alembic import op

revision = "0073_issuer_and_expiry_sources"
down_revision = "0072_policy_decision_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    db = bind.exec_driver_sql("SELECT current_database()").scalar_one()
    if db not in ("autoaxe_market", "autoaxe_dev", "autoaxe_test"):
        return
    for source, url in (
        ("nvda_ir", "https://nvidianews.nvidia.com/"),
        (
            "cboe_expiry",
            "https://www.cboe.com/tradable-products/sp-500/spx-options/spx-specifications/",
        ),
    ):
        bind.exec_driver_sql(
            "INSERT INTO catalog.source_registry(source_id,provider,terms_url,permission_status,"
            "enabled,allow_fetch,allow_storage) VALUES (%s,%s,%s,'unverified',false,false,false) "
            "ON CONFLICT DO NOTHING",
            (source, source, url),
        )
        bind.exec_driver_sql(
            "INSERT INTO catalog.permission_versions "
            "SELECT source_id,permission_version,to_jsonb(r) "
            "FROM catalog.source_registry r WHERE source_id=%s ON CONFLICT DO NOTHING",
            (source,),
        )
    for table in (
        "official_document_reviews",
        "official_document_inbox",
        "official_document_scan_cursor",
    ):
        constraint = table + "_source_id_check"
        op.drop_constraint(constraint, table, schema="ops", type_="check")
        op.create_check_constraint(
            constraint,
            table,
            "source_id IN ('boj','sec_edgar','fed','boe','ecb','nvda_ir')",
            schema="ops",
        )
    name = bind.exec_driver_sql("""SELECT conname FROM pg_constraint
        WHERE conrelid='indicators.expiry_evidence'::regclass AND contype='c'
          AND strpos(pg_get_constraintdef(oid), 'source_id') > 0
          AND strpos(pg_get_constraintdef(oid), 'family') > 0""").scalar_one()
    op.drop_constraint(name, "expiry_evidence", schema="indicators", type_="check")
    op.create_check_constraint(
        "expiry_source_family",
        "expiry_evidence",
        "(source_id='occ' AND family IN ('EQUITY_OPTION','INDEX_OPTION')) OR "
        "(source_id='cme' AND family IN ('INDEX_FUTURE','SINGLE_STOCK_FUTURE')) OR "
        "(source_id='cboe_expiry' AND family IN ('EQUITY_OPTION','INDEX_OPTION') "
        "AND status<>'NO' AND NOT family_coverage)",
        schema="indicators",
    )
    op.drop_constraint(
        "expiry_product_calendar_source_id_check",
        "expiry_product_calendar",
        schema="indicators",
        type_="check",
    )
    op.create_check_constraint(
        "expiry_calendar_source_family",
        "expiry_product_calendar",
        "(source_id IN ('occ','cboe_expiry') AND family IN ('EQUITY_OPTION','INDEX_OPTION')) OR "
        "(source_id='cme' AND family IN ('INDEX_FUTURE','SINGLE_STOCK_FUTURE'))",
        schema="indicators",
    )
    op.execute("""ALTER TABLE indicators.corporate_guidance
        ADD COLUMN source_id text NOT NULL DEFAULT 'sec_edgar',
        ADD COLUMN document_ref text,
        ALTER COLUMN accession DROP NOT NULL,
        ADD CONSTRAINT guidance_document_identity CHECK (
          (source_id='sec_edgar' AND accession IS NOT NULL AND document_ref IS NULL) OR
          (source_id='nvda_ir' AND accession IS NULL AND document_ref IS NOT NULL
           AND document_ref ~ '^[0-9a-f]{64}$' AND permission_version IS NOT NULL)),
        ADD CONSTRAINT guidance_ir_identity
          UNIQUE(source_id,cik,document_ref,fiscal_period,metric,basis,permission_version)
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
