"""Non-executable owner drafts and immutable revision references."""

from alembic import op

revision = "0036_workflow_draft_registry"
down_revision = "0035_committed_condition_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_app":
        return
    op.execute("""
        CREATE TABLE control.workflow_drafts (
            owner_ref text NOT NULL REFERENCES identity.user_grants,
            draft_id text NOT NULL, latest_revision bigint NOT NULL CHECK(latest_revision>0),
            closed_at timestamptz, PRIMARY KEY(owner_ref,draft_id)
        );
        CREATE TABLE control.workflow_draft_revisions (
            owner_ref text NOT NULL, draft_id text NOT NULL,
            revision bigint NOT NULL CHECK(revision>0), workflow_id text NOT NULL,
            base_version bigint NOT NULL CHECK(base_version>=0), definition jsonb NOT NULL,
            content_hash char(64) NOT NULL, approval_hash char(64) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY(owner_ref,draft_id,revision),
            FOREIGN KEY(owner_ref,draft_id) REFERENCES control.workflow_drafts
        );
        CREATE INDEX workflow_draft_base_reverse
            ON control.workflow_draft_revisions(workflow_id,base_version);
        CREATE TABLE control.workflow_draft_group_refs (
            owner_ref text NOT NULL,draft_id text NOT NULL,revision bigint NOT NULL,
            node_id text NOT NULL,group_id text NOT NULL,group_version bigint NOT NULL,
            PRIMARY KEY(owner_ref,draft_id,revision,node_id,group_id,group_version),
            FOREIGN KEY(owner_ref,draft_id,revision) REFERENCES control.workflow_draft_revisions,
            FOREIGN KEY(group_id,group_version) REFERENCES control.stock_group_versions
        );
        CREATE INDEX workflow_draft_group_reverse
            ON control.workflow_draft_group_refs(group_id,group_version);
        CREATE TABLE control.workflow_draft_child_refs (
            owner_ref text NOT NULL,draft_id text NOT NULL,revision bigint NOT NULL,
            node_id text NOT NULL,child_id text NOT NULL,child_version bigint NOT NULL,
            PRIMARY KEY(owner_ref,draft_id,revision,node_id),
            FOREIGN KEY(owner_ref,draft_id,revision) REFERENCES control.workflow_draft_revisions,
            FOREIGN KEY(child_id,child_version) REFERENCES control.workflow_versions
        );
        CREATE INDEX workflow_draft_child_reverse
            ON control.workflow_draft_child_refs(child_id,child_version);
        GRANT SELECT,INSERT ON control.workflow_drafts,control.workflow_draft_revisions,
          control.workflow_draft_group_refs,control.workflow_draft_child_refs
          TO autoaxe_app_runtime;
        GRANT UPDATE(latest_revision,closed_at) ON control.workflow_drafts TO autoaxe_app_runtime;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
