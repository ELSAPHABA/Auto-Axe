"""Reference-only stateful condition history in the isolated DRY_RUN database."""

from alembic import op

revision = "0035_committed_condition_history"
down_revision = "0034_workflow_refresh_dispatch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        CREATE TABLE workflow.committed_condition_history (
            run_id text NOT NULL, request_id text NOT NULL,
            ordinal integer NOT NULL CHECK(ordinal BETWEEN 1 AND 32),
            snapshot_hash text NOT NULL CHECK(snapshot_hash ~ '^[0-9a-f]{64}$'),
            result_hash text NOT NULL CHECK(result_hash ~ '^[0-9a-f]{64}$'),
            as_of timestamptz NOT NULL,
            auto_refresh_requested boolean NOT NULL DEFAULT false,
            PRIMARY KEY(run_id,ordinal), UNIQUE(run_id,request_id),
            UNIQUE(run_id,as_of),
            FOREIGN KEY(run_id,request_id) REFERENCES workflow.market_capture_refs
        );
        GRANT SELECT,INSERT ON workflow.committed_condition_history TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_condition_history TO autoaxe_dry_run_read;
        CREATE TABLE workflow.committed_condition_generations (
            run_id text NOT NULL, parent_request_id text NOT NULL,
            followup_request_id text NOT NULL,
            generation text NOT NULL CHECK(generation ~ '^[0-9a-f]{64}$'),
            trigger_key text NOT NULL CHECK(trigger_key ~ '^[0-9a-f]{64}$'),
            trigger_nodes text[] NOT NULL CHECK(cardinality(trigger_nodes)>0),
            target_series text[] NOT NULL CHECK(cardinality(target_series)>0),
            PRIMARY KEY(run_id,parent_request_id), UNIQUE(run_id,followup_request_id),
            UNIQUE(run_id,trigger_key),
            FOREIGN KEY(run_id,parent_request_id)
                REFERENCES workflow.committed_condition_history(run_id,request_id),
            FOREIGN KEY(run_id,followup_request_id) REFERENCES workflow.market_captures
        );
        CREATE TABLE workflow.committed_condition_generation_outcomes (
            run_id text NOT NULL, parent_request_id text NOT NULL,
            status text NOT NULL CHECK(status IN ('applied','rejected')),
            reason text NOT NULL,
            PRIMARY KEY(run_id,parent_request_id),
            FOREIGN KEY(run_id,parent_request_id)
                REFERENCES workflow.committed_condition_generations
        );
        GRANT SELECT,INSERT ON workflow.committed_condition_generations,
            workflow.committed_condition_generation_outcomes TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_condition_generations,
            workflow.committed_condition_generation_outcomes TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
