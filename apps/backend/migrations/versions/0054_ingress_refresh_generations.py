"""Reference-only automatic refresh for the committed scalar ingress lane."""

from alembic import op

revision = "0054_ingress_refresh_generations"
down_revision = "0053_mixed_dry_run_actions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.market_ingress_runs ADD COLUMN refresh_scope text
          CHECK(refresh_scope IN ('ratios','yahoo-treasury','treasury-fallback'));
        ALTER TABLE workflow.market_ingress_polls
          DROP CONSTRAINT market_ingress_poll_result_check,
          ADD CONSTRAINT market_ingress_poll_result_check CHECK(
            (kind='ingress' AND result IN ('idle','received')) OR
            (kind='event' AND result IN ('idle','evaluated','waiting_ingress',
              'waiting_checkpoint','checkpointed','waiting_ingress_poll',
              'waiting_clock_poll','waiting_clock_recovery','waiting_ingress_snapshot',
              'waiting_refresh')) OR
            (kind='clock' AND result IN ('idle','clocked','waiting_checkpoint','checkpointed'))
          );
        CREATE TABLE workflow.market_ingress_refresh (
          run_id text NOT NULL REFERENCES workflow.market_ingress_runs(run_id),
          generation text NOT NULL CHECK(generation ~ '^[0-9a-f]{64}$'),
          parent_ordinal bigint NOT NULL,
          frame_hash text NOT NULL CHECK(frame_hash ~ '^[0-9a-f]{64}$'),
          epoch integer NOT NULL CHECK(epoch>=0),
          trigger_keys text[] NOT NULL CHECK(cardinality(trigger_keys) BETWEEN 1 AND 300),
          targets text[] NOT NULL CHECK(cardinality(targets) BETWEEN 1 AND 32),
          created_at timestamptz NOT NULL,
          deadline_at timestamptz NOT NULL CHECK(deadline_at>created_at),
          PRIMARY KEY(run_id,generation), UNIQUE(run_id,parent_ordinal),
          FOREIGN KEY(run_id,parent_ordinal)
            REFERENCES workflow.market_ingress_evaluations(run_id,ordinal)
        );
        CREATE TABLE workflow.market_ingress_refresh_hits (
          run_id text NOT NULL,
          trigger_key text NOT NULL CHECK(trigger_key ~ '^[0-9a-f]{64}$'),
          generation text NOT NULL,
          PRIMARY KEY(run_id,trigger_key),
          FOREIGN KEY(run_id,generation)
            REFERENCES workflow.market_ingress_refresh(run_id,generation)
        );
        CREATE TABLE workflow.market_ingress_refresh_outcomes (
          run_id text NOT NULL,
          generation text NOT NULL,
          status text NOT NULL CHECK(status IN ('applied','rejected','canceled')),
          reason text NOT NULL,
          ordinal bigint,
          PRIMARY KEY(run_id,generation), UNIQUE(run_id,ordinal),
          FOREIGN KEY(run_id,generation)
            REFERENCES workflow.market_ingress_refresh(run_id,generation),
          FOREIGN KEY(run_id,ordinal)
            REFERENCES workflow.market_ingress_evaluations(run_id,ordinal),
          CHECK((status='canceled')=(ordinal IS NULL))
        );
        GRANT SELECT,INSERT ON workflow.market_ingress_refresh,
          workflow.market_ingress_refresh_hits,workflow.market_ingress_refresh_outcomes
          TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.market_ingress_refresh,
          workflow.market_ingress_refresh_hits,workflow.market_ingress_refresh_outcomes
          TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
