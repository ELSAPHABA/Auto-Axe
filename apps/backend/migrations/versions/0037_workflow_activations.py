"""Activation-aware DRY_RUN intent uniqueness; preserve all legacy rows."""

from alembic import op

revision = "0037_workflow_activations"
down_revision = "0036_workflow_draft_registry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        ALTER TABLE workflow.intents
          ADD COLUMN activation_id char(64),
          ADD COLUMN action_ordinal bigint,
          ADD COLUMN payload_hash char(64),
          ADD CONSTRAINT intent_activation_metadata CHECK (
            (activation_id IS NULL AND action_ordinal IS NULL AND payload_hash IS NULL
              AND NOT (payload ? 'activation_id') AND NOT (payload ? 'action_ordinal'))
            OR
            (activation_id IS NOT NULL AND action_ordinal IS NOT NULL AND payload_hash IS NOT NULL
              AND activation_id ~ '^[0-9a-f]{64}$' AND payload_hash ~ '^[0-9a-f]{64}$'
              AND action_ordinal = 0
              AND (payload->>'activation_id') IS NOT DISTINCT FROM activation_id::text
              AND (payload->'action_ordinal') IS NOT DISTINCT FROM to_jsonb(action_ordinal))
          );
        ALTER TABLE workflow.intents DROP CONSTRAINT intents_run_id_node_id_reset_epoch_key;
        CREATE UNIQUE INDEX intents_legacy_epoch_unique
          ON workflow.intents(run_id,node_id,reset_epoch) WHERE activation_id IS NULL;
        CREATE UNIQUE INDEX intents_activation_unique
          ON workflow.intents(run_id,node_id,reset_epoch,activation_id,action_ordinal)
          WHERE activation_id IS NOT NULL;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
