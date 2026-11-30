"""Explicit mixed worker enrollment and mode-local poll evidence."""

from alembic import op

revision = "0051_mixed_worker_readiness"
down_revision = "0050_mixed_condition_anchors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one() != "autoaxe_dry_run":
        return
    op.execute("""
        CREATE TABLE workflow.committed_mixed_workers (
          run_id text PRIMARY KEY REFERENCES workflow.runs(run_id),
          auth_version bigint NOT NULL,
          policy_hash text NOT NULL CHECK(policy_hash ~ '^[0-9a-f]{64}$'),
          enrolled_at timestamptz NOT NULL DEFAULT clock_timestamp()
        );
        CREATE TABLE workflow.committed_mixed_polls (
          run_id text NOT NULL REFERENCES workflow.committed_mixed_workers(run_id),
          kind text NOT NULL CHECK(kind IN ('clock','event')),
          checked_at timestamptz NOT NULL,
          result text NOT NULL CHECK(
            (kind='clock' AND result IN ('idle','clocked','waiting_clock_recovery'))
            OR (kind='event' AND result IN ('idle','evaluated','waiting_clock_poll'))
          ),
          continuity_since timestamptz CHECK(continuity_since<=checked_at),
          PRIMARY KEY(run_id,kind)
        );
        GRANT SELECT,INSERT ON workflow.committed_mixed_workers TO autoaxe_dry_run_runtime;
        GRANT SELECT,INSERT ON workflow.committed_mixed_polls TO autoaxe_dry_run_runtime;
        GRANT UPDATE(checked_at,result,continuity_since)
          ON workflow.committed_mixed_polls TO autoaxe_dry_run_runtime;
        GRANT SELECT ON workflow.committed_mixed_workers,workflow.committed_mixed_polls
          TO autoaxe_dry_run_read;
    """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
