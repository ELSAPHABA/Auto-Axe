"""Committed market reference inbox, scoped to opt-in DRY_RUN runs."""

from alembic import op

revision = "0038_workflow_market_ingress"
down_revision = "0037_workflow_activations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind().exec_driver_sql("SELECT current_database()").scalar_one()
    if db == "autoaxe_market":
        # Only the observation-recorded reference envelope, not generic job
        # or future order/price payloads. Market read role cannot acknowledge.
        op.execute("""
            CREATE VIEW market.workflow_observation_events AS
              SELECT event_id,aggregate_id AS series_id,aggregate_version AS series_version,
                     envelope
              FROM ops.outbox
              WHERE event_type='market.observation.recorded'
                AND origin_db='autoaxe_market' AND aggregate_type='market_series';
            GRANT SELECT ON market.workflow_observation_events TO autoaxe_market_read;
        """)
    elif db == "autoaxe_dry_run":
        op.execute("""
            CREATE TABLE workflow.market_ingress_runs (
              run_id text PRIMARY KEY REFERENCES workflow.runs,
              auth_version bigint NOT NULL,
              enrolled_at timestamptz NOT NULL DEFAULT clock_timestamp(),
              status text NOT NULL DEFAULT 'active' CHECK(status IN ('active','blocked','stopped')),
              reason text,
              CHECK((status='active')=(reason IS NULL))
            );
            CREATE TABLE workflow.market_ingress_series (
              run_id text NOT NULL REFERENCES workflow.market_ingress_runs,
              series_id text NOT NULL, source_id text NOT NULL,
              permission_version bigint NOT NULL, mapping_version bigint NOT NULL,
              baseline_version bigint NOT NULL CHECK(baseline_version>=0),
              last_version bigint NOT NULL CHECK(last_version>=baseline_version),
              PRIMARY KEY(run_id,series_id)
            );
            CREATE TABLE workflow.market_ingress_refs (
              run_id text NOT NULL, series_id text NOT NULL,
              series_version bigint NOT NULL CHECK(series_version>0),
              event_id uuid NOT NULL, observation_id uuid NOT NULL,
              revision bigint NOT NULL CHECK(revision>0),
              permission_version bigint NOT NULL, mapping_version bigint NOT NULL,
              source_event_at timestamptz, available_at timestamptz NOT NULL,
              ingested_at timestamptz NOT NULL,
              envelope_hash char(64) NOT NULL CHECK(envelope_hash ~ '^[0-9a-f]{64}$'),
              status text NOT NULL CHECK(status IN ('ready','unknown')),
              reason text NOT NULL,
              received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
              PRIMARY KEY(run_id,series_id,series_version),
              UNIQUE(run_id,event_id), UNIQUE(run_id,observation_id),
              FOREIGN KEY(run_id,series_id) REFERENCES workflow.market_ingress_series
            );
            GRANT SELECT,INSERT ON workflow.market_ingress_runs,workflow.market_ingress_series,
              workflow.market_ingress_refs TO autoaxe_dry_run_runtime;
            GRANT UPDATE(status,reason) ON workflow.market_ingress_runs TO autoaxe_dry_run_runtime;
            GRANT UPDATE(last_version) ON workflow.market_ingress_series TO autoaxe_dry_run_runtime;
            GRANT SELECT ON workflow.market_ingress_runs,workflow.market_ingress_series,
              workflow.market_ingress_refs TO autoaxe_dry_run_read;
        """)


def downgrade() -> None:
    raise RuntimeError("restore an approved backup to downgrade")
