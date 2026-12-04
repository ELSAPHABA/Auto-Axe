"""SEIBro browser authorization is checked before consuming daily DB slots."""

import sys

import pytest

from autoaxe.entrypoints import seibro_review_cli


@pytest.mark.parametrize("operation", ["capture-browser", "capture-daily", "run-daily"])
def test_seibro_egress_gate_before_db_reservation(monkeypatch, operation):
    monkeypatch.setenv("AUTOAXE_MARKET_RUNTIME_DSN", "postgresql://invalid.test/fixture")
    monkeypatch.setenv("AUTOAXE_SEIBRO_RESTRICTED_EGRESS_NETWORK", "fixture-isolation")
    monkeypatch.delenv("AUTOAXE_SEIBRO_BROWSER_EGRESS_VERIFIED", raising=False)
    monkeypatch.setattr(
        seibro_review_cli,
        "capture_daily",
        lambda *_args, **_kwargs: pytest.fail("browser invoked without egress approval"),
    )
    monkeypatch.setattr(
        seibro_review_cli,
        "capture_once",
        lambda *_args, **_kwargs: pytest.fail("browser invoked without egress approval"),
    )
    monkeypatch.setattr(
        seibro_review_cli,
        "run_daily_loop",
        lambda *_args, **_kwargs: pytest.fail("browser invoked without egress approval"),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["seibro_review_cli", operation, "--execute-approved", "--egress-verified"],
    )
    with pytest.raises(SystemExit, match="blocked or unavailable"):
        seibro_review_cli.main()
