"""One isolated synthetic condition replay lane. Never add it to generic ops.jobs."""

from alembic import op

revision = "0078_synthetic_replay_jobs"
down_revision = "0077_seibro_adapter_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one()
    if db != "autoaxe_backtest":
        return
    op.execute("""
        CREATE TABLE ops.synthetic_replay_jobs (
            id uuid PRIMARY KEY,
            owner_ref text COLLATE "C" NOT NULL CHECK (length(owner_ref) BETWEEN 1 AND 128),
            idempotency_key text COLLATE "C" NOT NULL
                CHECK (length(idempotency_key) BETWEEN 1 AND 128),
            request_bytes bytea NOT NULL CHECK (octet_length(request_bytes) BETWEEN 1 AND 1048576),
            request_sha256 text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
            total_cuts integer NOT NULL CHECK (total_cuts BETWEEN 1 AND 256),
            status text NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued','running','cancelled','completed')),
            generation bigint NOT NULL DEFAULT 0 CHECK (generation >= 0),
            lease_token uuid,
            lease_until timestamptz,
            completed_cuts integer NOT NULL DEFAULT 0
                CHECK (completed_cuts BETWEEN 0 AND total_cuts),
            checkpoint_sha256 text CHECK (checkpoint_sha256 ~ '^[0-9a-f]{64}$'),
            UNIQUE (owner_ref,idempotency_key),
            CHECK (request_sha256 = encode(sha256(request_bytes), 'hex')),
            CHECK ((completed_cuts = 0) = (checkpoint_sha256 IS NULL)),
            CHECK ((status = 'completed') = (completed_cuts = total_cuts)),
            CHECK ((status = 'running') = (lease_token IS NOT NULL)),
            CHECK ((status = 'running') = (lease_until IS NOT NULL)),
            CHECK (status <> 'queued' OR (generation = 0 AND completed_cuts = 0)),
            CHECK (status <> 'running' OR generation > 0)
        )
    """)
    op.execute("REVOKE ALL ON ops.synthetic_replay_jobs FROM PUBLIC")
    op.execute("""
        GRANT SELECT,
              INSERT (id,owner_ref,idempotency_key,request_bytes,request_sha256,total_cuts),
              UPDATE (status,generation,lease_token,lease_until,completed_cuts,checkpoint_sha256)
        ON ops.synthetic_replay_jobs TO autoaxe_backtest_runtime
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
