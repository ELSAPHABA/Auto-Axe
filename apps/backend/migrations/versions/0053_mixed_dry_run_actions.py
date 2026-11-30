"""Explicit reference-only committed DRY_RUN action admission."""

from alembic import op

revision = "0053_mixed_dry_run_actions"
down_revision = "0052_mixed_refresh_generations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.committed_mixed_workers ADD COLUMN intent_enabled boolean
          NOT NULL DEFAULT false;
        CREATE TABLE workflow.committed_mixed_action_attempts (
          run_id text NOT NULL,
          generation text NOT NULL,
          node_id text NOT NULL,
          activation_id text NOT NULL CHECK(activation_id ~ '^[0-9a-f]{64}$'),
          epoch integer NOT NULL CHECK(epoch>=0),
          trigger_refs_hash text NOT NULL CHECK(trigger_refs_hash ~ '^[0-9a-f]{64}$'),
          parent_ordinal integer NOT NULL,
          action_ordinal integer NOT NULL DEFAULT 0 CHECK(action_ordinal=0),
          PRIMARY KEY(run_id,generation,node_id),
          UNIQUE(run_id,activation_id),
          FOREIGN KEY(run_id,generation)
            REFERENCES workflow.committed_mixed_refresh(run_id,generation),
          FOREIGN KEY(run_id,parent_ordinal)
            REFERENCES workflow.committed_mixed_history(run_id,ordinal)
        );
        CREATE INDEX committed_mixed_action_attempt_node
          ON workflow.committed_mixed_action_attempts(run_id,node_id,parent_ordinal DESC);
        CREATE TABLE workflow.committed_mixed_action_rearms (
          run_id text NOT NULL,
          activation_id text NOT NULL,
          ordinal integer NOT NULL,
          PRIMARY KEY(run_id,activation_id),
          FOREIGN KEY(run_id,activation_id)
            REFERENCES workflow.committed_mixed_action_attempts(run_id,activation_id),
          FOREIGN KEY(run_id,ordinal) REFERENCES workflow.committed_mixed_history(run_id,ordinal)
        );
        CREATE TABLE workflow.committed_mixed_action_outcomes (
          run_id text NOT NULL,
          generation text NOT NULL,
          node_id text NOT NULL,
          status text NOT NULL CHECK(status IN ('intent','rejected','canceled')),
          reason text NOT NULL,
          ordinal integer,
          intent_id text UNIQUE CHECK(intent_id ~ '^[0-9a-f]{64}$'),
          intent_hash text CHECK(intent_hash ~ '^[0-9a-f]{64}$'),
          price_ref jsonb CHECK(jsonb_typeof(price_ref)='object'),
          PRIMARY KEY(run_id,generation,node_id),
          FOREIGN KEY(run_id,generation,node_id)
            REFERENCES workflow.committed_mixed_action_attempts(run_id,generation,node_id),
          FOREIGN KEY(run_id,ordinal) REFERENCES workflow.committed_mixed_history(run_id,ordinal),
          CHECK((status='canceled')=(ordinal IS NULL)),
          CHECK((status='intent')=(intent_id IS NOT NULL)),
          CHECK((status='intent')=(intent_hash IS NOT NULL)),
          CHECK((status='intent')=(price_ref IS NOT NULL))
        );
        CREATE TABLE workflow.committed_mixed_interrupts (
          run_id text PRIMARY KEY REFERENCES workflow.committed_mixed_workers(run_id),
          as_of timestamptz NOT NULL,
          approval_hash text NOT NULL CHECK(approval_hash ~ '^[0-9a-f]{64}$'),
          authority_hash text NOT NULL CHECK(authority_hash ~ '^[0-9a-f]{64}$'),
          evidence jsonb NOT NULL CHECK(jsonb_typeof(evidence)='object'),
          evidence_hash text NOT NULL CHECK(evidence_hash ~ '^[0-9a-f]{64}$')
        );
        GRANT SELECT,INSERT ON workflow.committed_mixed_action_attempts,
          workflow.committed_mixed_action_rearms,workflow.committed_mixed_action_outcomes,
          workflow.committed_mixed_interrupts TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_mixed_action_attempts,
          workflow.committed_mixed_action_rearms,workflow.committed_mixed_action_outcomes,
          workflow.committed_mixed_interrupts TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
