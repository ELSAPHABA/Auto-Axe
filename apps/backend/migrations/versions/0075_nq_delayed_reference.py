"""Add independent disabled Yahoo NQ reference, without inherited grants."""

import json
from dataclasses import asdict

from alembic import op
from sqlalchemy import text

from autoaxe.domain.market import YAHOO_NQ_ID, Series

revision = "0075_nq_delayed_reference"
down_revision = "0074_binance_options_snapshots"
branch_labels = None
depends_on = None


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
        VALUES ('yfinance_nq','Yahoo NQ delayed reference',
          'https://finance.yahoo.com/quote/NQ=F/','unverified',false,false,false)
          ON CONFLICT DO NOTHING;
        INSERT INTO catalog.permission_versions
          SELECT source_id,permission_version,to_jsonb(r) FROM catalog.source_registry r
          WHERE source_id='yfinance_nq' ON CONFLICT DO NOTHING;
    """)
    item = Series(
        YAHOO_NQ_ID,
        YAHOO_NQ_ID,
        "yfinance_nq",
        "NQ=F",
        "delayed_continuous_future",
        "USD/index_point",
        "USD",
        "1m",
        300,
    )
    instrument = "yfinance_nq:NQ=F:delayed_continuous_future"
    conn.execute(
        text(
            "INSERT INTO catalog.instruments VALUES "
            "(:i,'yfinance_nq','NQ=F','delayed_continuous_future','USD') "
            "ON CONFLICT DO NOTHING"
        ),
        {"i": instrument},
    )
    conn.execute(
        text(
            "INSERT INTO catalog.series VALUES "
            "(:sid,:sid,'yfinance_nq',:i,'USD/index_point','1m',300,1,1) "
            "ON CONFLICT DO NOTHING"
        ),
        {"sid": item.id, "i": instrument},
    )
    conn.execute(
        text(
            "INSERT INTO catalog.instrument_mappings VALUES "
            "(:sid,1,CAST(:definition AS jsonb)) ON CONFLICT DO NOTHING"
        ),
        {"sid": item.id, "definition": json.dumps(asdict(item))},
    )


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
