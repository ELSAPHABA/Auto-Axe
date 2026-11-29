"""Register a disabled, separately permissioned FedWatch archive source."""

import json
from dataclasses import asdict

from alembic import op
from sqlalchemy import text

from autoaxe.domain.market import Series

revision = "0027_fedwatch_archive"
down_revision = "0026_fedwatch"
branch_labels = None
depends_on = None
ENTRY = Series(
    "US_FED_RATE_PROBABILITY_ARCHIVE",
    "US_FED_RATE_PROBABILITY_ARCHIVE",
    "cme_fedwatch_archive",
    "FEDWATCH_ARCHIVE",
    "fomc_target_rate_probability",
    "percent",
    None,
    "snapshot",
    None,
)


def upgrade() -> None:
    conn = op.get_bind()
    if conn.exec_driver_sql("SELECT current_database()").scalar_one() not in (
        "autoaxe_market",
        "autoaxe_dev",
        "autoaxe_test",
    ):
        return
    op.execute("""
        INSERT INTO catalog.source_registry
          (source_id,provider,terms_url,permission_status,enabled,allow_fetch,allow_storage)
        VALUES ('cme_fedwatch_archive','Unofficial FedWatch tracker archive',
          'https://github.com/zuowood1234/cme-fedwatch-tracker',
          'unverified',false,false,false) ON CONFLICT DO NOTHING;
        INSERT INTO catalog.permission_versions
          SELECT source_id,permission_version,to_jsonb(r) FROM catalog.source_registry r
          WHERE source_id='cme_fedwatch_archive' ON CONFLICT DO NOTHING;
        ALTER TABLE ops.scrape_adapter_grants
          DROP CONSTRAINT scrape_adapter_grants_source_id_check,
          ADD CONSTRAINT scrape_adapter_grants_source_id_check
            CHECK (source_id IN ('cnn','dramexchange','naver','toss','cme_fedwatch',
                                 'cme_fedwatch_archive')),
          ADD CONSTRAINT fedwatch_archive_minimum_interval
            CHECK (source_id <> 'cme_fedwatch_archive' OR interval_seconds >= 3600);
        ALTER TABLE ops.scrape_schedule
          DROP CONSTRAINT scrape_schedule_source_id_check,
          ADD CONSTRAINT scrape_schedule_source_id_check
            CHECK (source_id IN ('cnn','dramexchange','naver','toss','cme_fedwatch',
                                 'cme_fedwatch_archive'));
    """)
    instrument = f"{ENTRY.source_id}:{ENTRY.symbol}:{ENTRY.instrument_type}"
    conn.execute(
        text(
            "INSERT INTO catalog.instruments VALUES (:i,:source,:symbol,:kind,NULL) "
            "ON CONFLICT DO NOTHING"
        ),
        {
            "i": instrument,
            "source": ENTRY.source_id,
            "symbol": ENTRY.symbol,
            "kind": ENTRY.instrument_type,
        },
    )
    conn.execute(
        text(
            "INSERT INTO catalog.series VALUES "
            "(:sid,:sid,:source,:i,'percent','snapshot',NULL,1,1) ON CONFLICT DO NOTHING"
        ),
        {"sid": ENTRY.id, "source": ENTRY.source_id, "i": instrument},
    )
    conn.execute(
        text(
            "INSERT INTO catalog.instrument_mappings VALUES (:sid,1,CAST(:definition AS jsonb)) "
            "ON CONFLICT DO NOTHING"
        ),
        {"sid": ENTRY.id, "definition": json.dumps(asdict(ENTRY))},
    )


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
