"""Persist reset-aware intent uniqueness and fixture refresh lifecycle."""

from alembic import op

revision = "0029_workflow_cycles"
down_revision = "0028_workflow_core"
branch_labels = None
depends_on = None

DRY = """
ALTER TABLE workflow.intents ADD COLUMN reset_epoch bigint NOT NULL DEFAULT 0
 CHECK(reset_epoch>=0);
ALTER TABLE workflow.intents DROP CONSTRAINT intents_run_id_node_id_key;
ALTER TABLE workflow.intents ADD UNIQUE(run_id,node_id,reset_epoch);

CREATE TABLE workflow.refresh_generations (
 run_id text NOT NULL REFERENCES workflow.runs,
 generation char(64) NOT NULL,
 node_id text NOT NULL,
 request jsonb NOT NULL,
 created_seq bigint NOT NULL,
 status text NOT NULL CHECK(status IN
 ('pending','completed','failed','expired','canceled','legacy_closed')),
 finished_seq bigint,
 reason text,
 PRIMARY KEY(run_id,generation),
 FOREIGN KEY(run_id,created_seq) REFERENCES workflow.evaluations(run_id,evaluation_seq),
 FOREIGN KEY(run_id,finished_seq) REFERENCES workflow.evaluations(run_id,evaluation_seq),
 CHECK(finished_seq IS NULL OR finished_seq>created_seq),
 CHECK((status='pending' AND finished_seq IS NULL AND reason IS NULL)
   OR (status<>'pending' AND reason IS NOT NULL)),
 CHECK(status<>'completed' OR finished_seq IS NOT NULL)
);
CREATE UNIQUE INDEX refresh_one_pending_per_node ON workflow.refresh_generations(run_id,node_id)
 WHERE status='pending';
-- Preserve exact pre-upgrade requests. Historic terminal status is not inferred.
INSERT INTO workflow.refresh_generations
 (run_id,generation,node_id,request,created_seq,status,reason)
 SELECT e.run_id, r.value->>'generation', r.value->>'node_id', r.value, e.evaluation_seq,
 CASE WHEN runs.state->'pending'->(r.value->>'node_id')=r.value
      THEN 'pending' ELSE 'legacy_closed' END,
 CASE WHEN runs.state->'pending'->(r.value->>'node_id')=r.value
      THEN NULL ELSE 'pre_upgrade_terminal_unknown' END
 FROM workflow.evaluations e JOIN workflow.runs runs USING(run_id)
 CROSS JOIN LATERAL jsonb_array_elements(e.result->'refresh_requests') r;
GRANT SELECT,INSERT ON workflow.refresh_generations TO autoaxe_dry_run_runtime;
GRANT UPDATE(status,finished_seq,reason) ON workflow.refresh_generations TO autoaxe_dry_run_runtime;
GRANT SELECT ON workflow.refresh_generations TO autoaxe_dry_run_read;
CREATE TABLE workflow.refresh_snapshots (
 run_id text NOT NULL,
 generation char(64) NOT NULL,
 event_id text NOT NULL,
 input_hash char(64) NOT NULL,
 input jsonb NOT NULL,
 recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(run_id,generation),
 UNIQUE(run_id,event_id),
 FOREIGN KEY(run_id,generation) REFERENCES workflow.refresh_generations(run_id,generation)
);
GRANT SELECT,INSERT ON workflow.refresh_snapshots TO autoaxe_dry_run_runtime;
GRANT SELECT ON workflow.refresh_snapshots TO autoaxe_dry_run_read;
"""


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() == "autoaxe_dry_run":
        op.execute(DRY)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
