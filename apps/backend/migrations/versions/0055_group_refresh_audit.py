"""Group refresh generation audit; no approved regular-price collection transport."""

from alembic import op

revision = "0055_group_refresh_audit"
down_revision = "0054_ingress_refresh_generations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.committed_group_workers ADD COLUMN refresh_audit boolean
          NOT NULL DEFAULT false;
        CREATE TABLE workflow.committed_group_refresh (
          run_id text NOT NULL REFERENCES workflow.committed_group_workers(run_id),
          generation text NOT NULL CHECK(generation ~ '^[0-9a-f]{64}$'),
          parent_ordinal integer NOT NULL,
          frame_hash text NOT NULL CHECK(frame_hash ~ '^[0-9a-f]{64}$'),
          epoch integer NOT NULL CHECK(epoch>=0),
          trigger_keys text[] NOT NULL CHECK(cardinality(trigger_keys) BETWEEN 1 AND 300),
          targets text[] NOT NULL CHECK(cardinality(targets) BETWEEN 1 AND 64),
          created_at timestamptz NOT NULL,
          deadline_at timestamptz NOT NULL CHECK(deadline_at>created_at),
          PRIMARY KEY(run_id,generation), UNIQUE(run_id,parent_ordinal),
          FOREIGN KEY(run_id,parent_ordinal)
            REFERENCES workflow.committed_group_history(run_id,ordinal)
        );
        CREATE TABLE workflow.committed_group_refresh_hits (
          run_id text NOT NULL,
          trigger_key text NOT NULL CHECK(trigger_key ~ '^[0-9a-f]{64}$'),
          generation text NOT NULL,
          PRIMARY KEY(run_id,trigger_key),
          FOREIGN KEY(run_id,generation)
            REFERENCES workflow.committed_group_refresh(run_id,generation)
        );
        CREATE TABLE workflow.committed_group_refresh_outcomes (
          run_id text NOT NULL,
          generation text NOT NULL,
          status text NOT NULL CHECK(status IN ('rejected','canceled')),
          reason text NOT NULL CHECK(reason IN ('unsupported_group_transport','deadline',
            'clock_or_input_discontinuity','operator_stop','interrupt_stop',
            'reset_epoch_changed','source_authority_changed')),
          ordinal integer,
          PRIMARY KEY(run_id,generation), UNIQUE(run_id,ordinal),
          FOREIGN KEY(run_id,generation)
            REFERENCES workflow.committed_group_refresh(run_id,generation),
          FOREIGN KEY(run_id,ordinal)
            REFERENCES workflow.committed_group_history(run_id,ordinal),
          CHECK((status='canceled')=(ordinal IS NULL))
        );
        GRANT SELECT,INSERT ON workflow.committed_group_refresh,
          workflow.committed_group_refresh_hits,workflow.committed_group_refresh_outcomes
          TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_group_refresh,
          workflow.committed_group_refresh_hits,workflow.committed_group_refresh_outcomes
          TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
