"""Separate disabled equity price scope; no existing grant inheritance."""

import json
from dataclasses import asdict

from alembic import op
from sqlalchemy import text

from autoaxe.domain.market import Series

revision = "0045_equity_regular_price"
down_revision = "0044_market_readiness_barrier"
branch_labels = None
depends_on = None
SOURCE = "yfinance_equity_price"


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
        VALUES ('yfinance_equity_price','Yahoo equity price candidate',
          'https://finance.yahoo.com/','unverified',false,false,false) ON CONFLICT DO NOTHING;
        INSERT INTO catalog.permission_versions
          SELECT source_id,permission_version,to_jsonb(r) FROM catalog.source_registry r
          WHERE source_id='yfinance_equity_price' ON CONFLICT DO NOTHING;
    """)
    for symbol, kind in (("NVDA", "us_equity"), ("QLD", "us_etf")):
        sid = f"{symbol}_REGULAR_PRICE"
        instrument = f"{SOURCE}:{symbol}:{kind}"
        entry = Series(sid, sid, SOURCE, symbol, kind, "USD", "USD", "ticker", 10)
        conn.execute(
            text(
                "INSERT INTO catalog.instruments VALUES (:i,:source,:symbol,:kind,'USD') "
                "ON CONFLICT DO NOTHING"
            ),
            {"i": instrument, "source": SOURCE, "symbol": symbol, "kind": kind},
        )
        conn.execute(
            text(
                "INSERT INTO catalog.series VALUES (:sid,:sid,:source,:i,'USD','ticker',10,1,1) "
                "ON CONFLICT DO NOTHING"
            ),
            {"sid": sid, "source": SOURCE, "i": instrument},
        )
        conn.execute(
            text(
                "INSERT INTO catalog.instrument_mappings "
                "VALUES (:sid,1,CAST(:definition AS jsonb)) ON CONFLICT DO NOTHING"
            ),
            {"sid": sid, "definition": json.dumps(asdict(entry))},
        )


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
