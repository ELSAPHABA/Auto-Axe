"""Separate Binance Options contract inventory with no US witching coupling."""

from alembic import op

revision = "0074_binance_options_snapshots"
down_revision = "0073_issuer_and_expiry_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    db = bind.exec_driver_sql("SELECT current_database()").scalar_one()
    if db not in ("autoaxe_market", "autoaxe_dev", "autoaxe_test"):
        return
    op.execute("""INSERT INTO catalog.source_registry
       (source_id,provider,terms_url,permission_status,enabled,allow_fetch,allow_storage)
       VALUES ('binance_options','binance_options',
       'https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-options/api/rest-api/market-data',
       'unverified',false,false,false) ON CONFLICT DO NOTHING;
       INSERT INTO catalog.permission_versions
       SELECT source_id,permission_version,to_jsonb(r) FROM catalog.source_registry r
       WHERE source_id='binance_options' ON CONFLICT DO NOTHING;
       CREATE TABLE indicators.binance_options_snapshots (
         id uuid PRIMARY KEY, source_id text NOT NULL CHECK(source_id='binance_options'),
         permission_version integer NOT NULL, server_at timestamptz NOT NULL,
         captured_at timestamptz NOT NULL,
         available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
         raw_sha256 char(64) NOT NULL CHECK(raw_sha256 ~ '^[0-9a-f]{64}$'),
         content_hash char(64) NOT NULL CHECK(content_hash ~ '^[0-9a-f]{64}$'),
         contracts jsonb NOT NULL CHECK(jsonb_typeof(contracts)='array'
           AND jsonb_array_length(contracts) BETWEEN 1 AND 10000),
         FOREIGN KEY(source_id,permission_version)
           REFERENCES catalog.permission_versions(source_id,permission_version),
         UNIQUE(source_id,permission_version,raw_sha256), CHECK(available_at>=captured_at)
       );
       CREATE INDEX binance_options_pit ON indicators.binance_options_snapshots
         (permission_version,available_at DESC,id);
    """)
    op.execute(f"GRANT SELECT,INSERT ON indicators.binance_options_snapshots TO {db}_runtime")
    op.execute(f"GRANT SELECT ON indicators.binance_options_snapshots TO {db}_read")


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
