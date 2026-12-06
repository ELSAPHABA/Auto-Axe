"""Commit-serialized observation publisher journal, prospectively only.

The singleton row UPDATE is transactional (unlike nextval()). Its row lock is
held through COMMIT/ROLLBACK, so another observation publisher cannot obtain
the next ordinal and commit ahead of an earlier participating transaction.
"""

from alembic import op

revision = "0068_market_publisher_journal"
down_revision = "0067_oil_history"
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
        CREATE TABLE market.publisher_commit_counter (
            stream_id text PRIMARY KEY
              CHECK (stream_id='market.observation.recorded'),
            last_ordinal bigint NOT NULL DEFAULT 0 CHECK (last_ordinal>=0)
        );
        INSERT INTO market.publisher_commit_counter(stream_id,last_ordinal)
        VALUES ('market.observation.recorded',0);

        CREATE TABLE market.publisher_journal (
            ordinal bigint PRIMARY KEY CHECK (ordinal>0),
            -- Preserve a forensic reference even if privileged test/admin
            -- code removes the original Outbox row. A read-side missing
            -- JOIN row is a hard journal gap, never a silent cascade.
            event_id uuid NOT NULL UNIQUE,
            series_id text NOT NULL,
            series_version bigint NOT NULL CHECK (series_version>0),
            envelope_hash char(64) NOT NULL
              CHECK (envelope_hash ~ '^[0-9a-f]{64}$'),
            UNIQUE(series_id,series_version)
        );

        CREATE FUNCTION market.append_observation_publisher_journal()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$
        DECLARE next_ordinal bigint;
        BEGIN
            IF NEW.event_type <> 'market.observation.recorded' THEN
                RETURN NEW;
            END IF;
            IF NEW.origin_db IS DISTINCT FROM current_database()
               OR NEW.aggregate_type IS DISTINCT FROM 'market_series'
               OR NEW.aggregate_version < 1
               OR NEW.envelope->>'event_id' IS DISTINCT FROM NEW.event_id::text
               OR NEW.envelope->>'event_type' IS DISTINCT FROM NEW.event_type
               OR NEW.envelope->>'origin_db' IS DISTINCT FROM NEW.origin_db
               OR NEW.envelope->>'aggregate_type' IS DISTINCT FROM NEW.aggregate_type
               OR NEW.envelope->>'aggregate_id' IS DISTINCT FROM NEW.aggregate_id
               OR NEW.envelope->>'series_id' IS DISTINCT FROM NEW.aggregate_id
               OR NEW.envelope->>'aggregate_version'
                    IS DISTINCT FROM NEW.aggregate_version::text
            THEN
                RAISE EXCEPTION 'publisher observation outbox identity mismatch'
                    USING ERRCODE='23514';
            END IF;
            UPDATE market.publisher_commit_counter
               SET last_ordinal=last_ordinal+1
             WHERE stream_id='market.observation.recorded'
             RETURNING last_ordinal INTO next_ordinal;
            IF next_ordinal IS NULL THEN
                RAISE EXCEPTION 'publisher journal counter missing'
                    USING ERRCODE='23514';
            END IF;
            INSERT INTO market.publisher_journal
                (ordinal,event_id,series_id,series_version,envelope_hash)
            VALUES (
                next_ordinal,NEW.event_id,NEW.aggregate_id,NEW.aggregate_version,
                encode(sha256(convert_to(NEW.envelope::text,'UTF8')),'hex')
            );
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER publisher_journal_after_observation
          AFTER INSERT ON ops.outbox
          FOR EACH ROW EXECUTE FUNCTION market.append_observation_publisher_journal();

        CREATE VIEW market.publisher_journal_events AS
          SELECT j.ordinal,j.event_id,j.series_id,j.series_version,
                 j.envelope_hash,o.envelope,
                 encode(sha256(convert_to(o.envelope::text,'UTF8')),'hex')
                   AS observed_hash
            FROM market.publisher_journal j
            JOIN ops.outbox o ON o.event_id=j.event_id
           WHERE o.event_type='market.observation.recorded'
             AND o.origin_db=current_database()
             AND o.aggregate_type='market_series'
             AND o.aggregate_id=j.series_id
             AND o.aggregate_version=j.series_version;
    """)
    database = op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one()
    op.execute(
        f"GRANT SELECT ON market.publisher_journal_events,"
        f"market.publisher_commit_counter TO {database}_read"
    )


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
