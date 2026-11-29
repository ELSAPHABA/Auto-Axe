"""Append-only archive and release markers, retaining definitions and run history."""

from alembic import op

revision = "0032_workflow_lifecycle"
down_revision = "0031_workflow_inbox"
branch_labels = None
depends_on = None

APP = """
CREATE TABLE control.workflow_version_archives (
 workflow_id text NOT NULL, workflow_version bigint NOT NULL,
 archived_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(workflow_id,workflow_version),
 FOREIGN KEY(workflow_id,workflow_version) REFERENCES control.workflow_versions
);
CREATE TABLE control.run_reference_releases (
 run_id text PRIMARY KEY REFERENCES control.run_imports,
 disposition text NOT NULL CHECK(disposition IN ('abandoned','released')),
 released_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
GRANT SELECT,INSERT ON control.workflow_version_archives,control.run_reference_releases
 TO autoaxe_app_runtime;
"""


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() == "autoaxe_app":
        op.execute(APP)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
