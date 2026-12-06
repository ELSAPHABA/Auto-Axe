"""Reference-only durable consumer inbox and post-commit delivery acknowledgement.

Ack is proof of a DRY_RUN inbox reference commit, NOT of workflow evaluation.
All tables are local to their respective DB; no cross-database transaction.
"""

from alembic import op

revision = "0069_publisher_delivery"
down_revision = "0068_market_publisher_journal"
branch_labels = None
depends_on = None

CONSUMER = "phase3-market-observation-reference"


def upgrade() -> None:
    db = op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one()
    if db == "autoaxe_dry_run":
        op.execute(f"""
            CREATE TABLE workflow.publisher_reference_checkpoint (
                consumer text PRIMARY KEY CHECK (consumer='{CONSUMER}'),
                received_ordinal bigint NOT NULL DEFAULT 0 CHECK(received_ordinal>=0),
                updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
            );
            CREATE TABLE workflow.publisher_reference_inbox (
                consumer text NOT NULL CHECK (consumer='{CONSUMER}'),
                ordinal bigint NOT NULL CHECK (ordinal>0),
                event_id uuid NOT NULL,
                series_id text NOT NULL,
                series_version bigint NOT NULL CHECK(series_version>0),
                envelope_hash char(64) NOT NULL
                  CHECK (envelope_hash ~ '^[0-9a-f]{{64}}$'),
                receipt_hash char(64) NOT NULL
                  CHECK (receipt_hash ~ '^[0-9a-f]{{64}}$'),
                received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                PRIMARY KEY(consumer,ordinal),
                UNIQUE(consumer,event_id),
                FOREIGN KEY(consumer) REFERENCES workflow.publisher_reference_checkpoint(consumer)
            );
            GRANT SELECT,INSERT ON workflow.publisher_reference_inbox
              TO autoaxe_dry_run_runtime;
            GRANT SELECT,INSERT,UPDATE ON workflow.publisher_reference_checkpoint
              TO autoaxe_dry_run_runtime;
            GRANT SELECT ON workflow.publisher_reference_inbox,
              workflow.publisher_reference_checkpoint TO autoaxe_dry_run_read;
        """)
    elif db in ("autoaxe_market", "autoaxe_dev", "autoaxe_test"):
        op.execute(f"""
            CREATE TABLE market.publisher_reference_ack_checkpoint (
                consumer text PRIMARY KEY CHECK (consumer='{CONSUMER}'),
                acknowledged_ordinal bigint NOT NULL DEFAULT 0
                  CHECK(acknowledged_ordinal>=0),
                updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
            );
            CREATE TABLE market.publisher_reference_acks (
                consumer text NOT NULL CHECK (consumer='{CONSUMER}'),
                ordinal bigint NOT NULL CHECK(ordinal>0),
                event_id uuid NOT NULL,
                receipt_hash char(64) NOT NULL
                  CHECK(receipt_hash ~ '^[0-9a-f]{{64}}$'),
                acknowledged_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                PRIMARY KEY(consumer,ordinal),
                UNIQUE(consumer,event_id),
                FOREIGN KEY(consumer)
                  REFERENCES market.publisher_reference_ack_checkpoint(consumer)
            );
        """)
        op.execute(f"GRANT SELECT,INSERT ON market.publisher_reference_acks TO {db}_runtime")
        op.execute(
            f"GRANT SELECT,INSERT,UPDATE ON market.publisher_reference_ack_checkpoint "
            f"TO {db}_runtime"
        )
        op.execute(
            f"GRANT SELECT ON market.publisher_journal_events,"
            f"market.publisher_commit_counter TO {db}_runtime"
        )
        op.execute(
            f"GRANT SELECT ON market.publisher_reference_acks,"
            f"market.publisher_reference_ack_checkpoint TO {db}_read"
        )


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
