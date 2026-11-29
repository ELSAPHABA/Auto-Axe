"""Versioned definitions and fixture DRY_RUN mode-local execution ledger."""

from alembic import op

revision = "0028_workflow_core"
down_revision = "0027_fedwatch_archive"
branch_labels = None
depends_on = None

APP = """
CREATE SCHEMA control;
CREATE TABLE control.stock_groups (
 group_id text PRIMARY KEY, owner_ref text NOT NULL REFERENCES identity.user_grants,
 latest_version bigint NOT NULL CHECK(latest_version>0),
 retired_at timestamptz, created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE control.stock_group_versions (
 group_id text NOT NULL REFERENCES control.stock_groups,
 version bigint NOT NULL CHECK(version>0), definition jsonb NOT NULL,
 checksum char(64) NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(group_id,version)
);
CREATE TABLE control.workflows (
 workflow_id text PRIMARY KEY, owner_ref text NOT NULL REFERENCES identity.user_grants,
 latest_version bigint NOT NULL CHECK(latest_version>0),
 retired_at timestamptz, created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE control.workflow_versions (
 workflow_id text NOT NULL REFERENCES control.workflows,
 version bigint NOT NULL CHECK(version>0), definition jsonb NOT NULL,
 checksum char(64) NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(workflow_id,version)
);
CREATE TABLE control.group_references (
 workflow_id text NOT NULL, workflow_version bigint NOT NULL,
 group_id text NOT NULL, group_version bigint NOT NULL,
 FOREIGN KEY(workflow_id,workflow_version) REFERENCES control.workflow_versions,
 FOREIGN KEY(group_id,group_version) REFERENCES control.stock_group_versions,
 PRIMARY KEY(workflow_id,workflow_version,group_id,group_version)
);
CREATE INDEX group_references_reverse ON control.group_references(group_id,group_version);
CREATE TABLE control.workflow_references (
 workflow_id text NOT NULL, workflow_version bigint NOT NULL,
 child_id text NOT NULL, child_version bigint NOT NULL,
 FOREIGN KEY(workflow_id,workflow_version) REFERENCES control.workflow_versions,
 FOREIGN KEY(child_id,child_version) REFERENCES control.workflow_versions,
 PRIMARY KEY(workflow_id,workflow_version,child_id,child_version)
);
CREATE INDEX workflow_references_reverse ON control.workflow_references(child_id,child_version);
CREATE TABLE control.run_imports (
 run_id text PRIMARY KEY, owner_ref text NOT NULL REFERENCES identity.user_grants,
 workflow_id text NOT NULL, workflow_version bigint NOT NULL,
 payload jsonb NOT NULL, payload_hash char(64) NOT NULL,
 status text NOT NULL CHECK(status IN ('reserved','imported')),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 imported_at timestamptz,
 FOREIGN KEY(workflow_id,workflow_version) REFERENCES control.workflow_versions
);
CREATE INDEX run_imports_owner ON control.run_imports(owner_ref,workflow_id);
CREATE INDEX run_imports_workflow ON control.run_imports(workflow_id,workflow_version);
GRANT USAGE ON SCHEMA control TO autoaxe_app_runtime;
GRANT SELECT,INSERT,UPDATE ON control.stock_groups,control.workflows,control.run_imports
 TO autoaxe_app_runtime;
GRANT SELECT,INSERT ON control.stock_group_versions,control.workflow_versions,
 control.group_references,control.workflow_references TO autoaxe_app_runtime;
"""

DRY = """
CREATE SCHEMA workflow;
CREATE TABLE workflow.runs (
 run_id text PRIMARY KEY, owner_ref text NOT NULL, workflow_id text NOT NULL,
 workflow_version bigint NOT NULL CHECK(workflow_version>0), payload_hash char(64) NOT NULL,
 definition jsonb NOT NULL, state jsonb NOT NULL, evaluation_seq bigint NOT NULL DEFAULT 0,
 stopped boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 CHECK(evaluation_seq>=0)
);
CREATE INDEX workflow_runs_owner ON workflow.runs(owner_ref,workflow_id,stopped);
CREATE TABLE workflow.evaluations (
 run_id text NOT NULL REFERENCES workflow.runs,
 event_id text NOT NULL, evaluation_seq bigint NOT NULL CHECK(evaluation_seq>0),
 input_hash char(64) NOT NULL, input jsonb NOT NULL, result jsonb NOT NULL,
 committed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(run_id,event_id), UNIQUE(run_id,evaluation_seq)
);
CREATE TABLE workflow.observation_refs (
 run_id text NOT NULL REFERENCES workflow.runs, observation_id text NOT NULL,
 content_hash char(64) NOT NULL, PRIMARY KEY(run_id,observation_id)
);
CREATE TABLE workflow.intents (
 run_id text NOT NULL REFERENCES workflow.runs, intent_id char(64) PRIMARY KEY,
 node_id text NOT NULL, evaluation_seq bigint NOT NULL, payload jsonb NOT NULL,
 FOREIGN KEY(run_id,evaluation_seq) REFERENCES workflow.evaluations(run_id,evaluation_seq),
 UNIQUE(run_id,node_id)
);
CREATE TABLE workflow.stop_audit (
 run_id text PRIMARY KEY REFERENCES workflow.runs, reason text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
GRANT USAGE ON SCHEMA workflow TO autoaxe_dry_run_runtime,autoaxe_dry_run_read;
GRANT SELECT,INSERT,UPDATE ON workflow.runs TO autoaxe_dry_run_runtime;
GRANT SELECT,INSERT ON workflow.evaluations,workflow.observation_refs,workflow.intents,
 workflow.stop_audit TO autoaxe_dry_run_runtime;
GRANT SELECT ON ALL TABLES IN SCHEMA workflow TO autoaxe_dry_run_read;
"""


def upgrade() -> None:
    db = op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one()
    if db == "autoaxe_app":
        op.execute(APP)
    elif db == "autoaxe_dry_run":
        op.execute(DRY)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
