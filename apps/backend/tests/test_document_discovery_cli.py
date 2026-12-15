"""Offline CLI opt-in, source selection and partial failure contracts."""

import json
import sys
from pathlib import Path

import pytest

from autoaxe.application.document_scheduler import Scan
from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.entrypoints import document_scheduler_cli as cli


def invoke(monkeypatch, args, scan):
    monkeypatch.setenv("AUTOAXE_MARKET_RUNTIME_DSN", "fixture-unused")
    monkeypatch.setattr(sys, "argv", ["document_scheduler_cli", *args])
    monkeypatch.setattr(cli, "scan_once", scan)
    cli.main()


@pytest.mark.parametrize(
    "args",
    [
        ["--sources", "fed", "--discover", "fed"],
        ["--execute-approved", "--sources", "fed", "--discover", "ecb"],
        ["--execute-approved", "--sources", "fed"],
        ["--execute-approved", "--sources", "nvda_ir"],
        ["--execute-approved", "--sources", "boj", "--discover", "boj"],
        ["--execute-approved", "--sources", "boj", "--recheck-revisions"],
    ],
)
def test_invalid_discovery_selection_has_no_io(monkeypatch, args):
    with pytest.raises(SystemExit) as result:
        invoke(monkeypatch, args, lambda *a, **kw: pytest.fail("unexpected scan"))
    assert result.value.code == 2


def test_automatic_partial_failure_continues_and_exits_nonzero(monkeypatch, capsys):
    calls = []

    def scan(dsn, client, source, **kwargs):
        assert not client.trust_env and not client.follow_redirects
        assert kwargs["automatic"] is True
        calls.append(source)
        if source == "boe":
            raise OfficialSourceError("fixture failed")
        return Scan("2025", None)

    with pytest.raises(SystemExit) as result:
        invoke(
            monkeypatch,
            ["--execute-approved", "--sources", "fed", "boe", "--discover", "fed", "boe"],
            scan,
        )
    assert result.value.code == 1
    assert calls == ["boe", "fed"]
    assert capsys.readouterr().out.splitlines() == [
        "boe: not_due_or_unavailable",
        "fed: no_new_document",
    ]


def test_mixed_reviewed_and_automatic_sources(monkeypatch, tmp_path: Path):
    plan = tmp_path / "reviewed.json"
    plan.write_text(
        json.dumps(
            [
                {
                    "source": "fed",
                    "decision_date": "2025-12-10",
                    "url": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20251210a.htm",
                }
            ]
        ),
        encoding="utf-8",
    )
    calls = {}

    def scan(dsn, client, source, **kwargs):
        calls[source] = kwargs
        return Scan("2025", None)

    args = [
        "--execute-approved",
        "--sources",
        "fed",
        "nvda_ir",
        "--policy-plan",
        str(plan),
        "--discover",
        "nvda_ir",
    ]
    invoke(monkeypatch, args, scan)
    assert calls["nvda_ir"]["automatic"] is True
    assert calls["nvda_ir"]["ir_plan"] == ()
    assert calls["fed"]["automatic"] is False
    assert len(calls["fed"]["policy_plan"]) == 1
    with pytest.raises(SystemExit) as result:
        invoke(monkeypatch, args + ["fed"], lambda *a, **kw: pytest.fail("unexpected scan"))
    assert result.value.code == 2


def test_legacy_unavailable_exit_behavior_unchanged(monkeypatch, capsys):
    def scan(*args, **kwargs):
        assert kwargs["automatic"] is False
        raise OfficialSourceError("fixture failed")

    invoke(monkeypatch, ["--execute-approved", "--sources", "boj"], scan)
    assert capsys.readouterr().out.strip() == "boj: not_due_or_unavailable"


def test_revision_recheck_only_applies_to_selected_automatic_sources(monkeypatch):
    calls = {}

    def scan(dsn, client, source, **kwargs):
        calls[source] = kwargs
        return Scan("2025", None)

    invoke(
        monkeypatch,
        [
            "--execute-approved",
            "--sources",
            "boj",
            "fed",
            "--discover",
            "fed",
            "--recheck-revisions",
        ],
        scan,
    )
    assert calls["fed"]["automatic"] and calls["fed"]["recheck_revisions"]
    assert not calls["boj"]["automatic"] and not calls["boj"]["recheck_revisions"]
