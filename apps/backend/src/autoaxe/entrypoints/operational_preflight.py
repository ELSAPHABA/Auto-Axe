"""Read-only operational prerequisite checks; no provider call or DB mutation."""

import os

import psycopg

from autoaxe.entrypoints.auth import _config


def main() -> None:
    try:
        _config()
        for key, db, role in (
            ("AUTOAXE_MARKET_READ_DSN", "autoaxe_market", "autoaxe_market_read"),
            ("AUTOAXE_APP_RUNTIME_DSN", "autoaxe_app", "autoaxe_app_runtime"),
        ):
            with psycopg.connect(os.environ[key], connect_timeout=3) as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                if conn.execute("SELECT current_database(),current_user").fetchone() != (db, role):
                    raise ValueError("unexpected database or role")
                # The migration owner, not a runtime role, verifies the exact
                # Alembic revision. Verify required schema using actual role
                # access, without elevating privileges just for a healthcheck.
                if db == "autoaxe_market":
                    conn.execute(
                        "SELECT net_display_rounding_usd FROM indicators.seibro_top50_rows LIMIT 0"
                    )
                    if conn.execute(
                        "SELECT count(*) FROM catalog.series WHERE series_id IN "
                        "('US_FED_RATE_PROBABILITY','US_FED_RATE_PROBABILITY_ARCHIVE')"
                    ).fetchone() != (2,):
                        raise ValueError("FedWatch migration required")
                    if not conn.execute("SELECT 1 FROM catalog.series LIMIT 1").fetchone():
                        raise ValueError("market registry not provisioned")
                elif not conn.execute(
                    "SELECT 1 FROM identity.user_grants WHERE subject_ref=%s "
                    "AND revoked_at IS NULL AND scopes ? 'indicators:read'",
                    (os.environ["AUTOAXE_OWNER_SUBJECT_REF"],),
                ).fetchone():
                    raise ValueError("owner identity not provisioned")
    except Exception:
        raise SystemExit(
            "Phase 2 DB/OIDC configuration preflight failed; inspect privately"
        ) from None
    print("Phase 2 existing database roles, required schema and owner configuration verified")


if __name__ == "__main__":
    main()
