"""Secret-free failure evidence, without contacting a database."""

import json
import queue

import phase2_soak as soak
import psycopg
import pytest


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ('data: {"reason":"version_gap"}', "version_gap"),
        ('data: {"reason":"authority_unavailable"}', "authority_unavailable"),
        ('data: {"reason":"private DSN"}', "unknown"),
        ('data: {"reason":[]}', "unknown"),
        ("data: invalid json", "unknown"),
        ("", "unknown"),
    ],
)
def test_resync_reason_is_allowlisted(payload, reason):
    assert soak.sse_reason(payload) == reason


def test_worker_failure_envelope_survives_broken_pipe(monkeypatch, capsys):
    def fail(diagnostic):
        diagnostic["stage"] = "poll"
        raise psycopg.OperationalError("Address already in use (10048), secret password")

    monkeypatch.setattr(soak, "worker", fail)
    assert soak.worker_main() == 1
    raw = capsys.readouterr().out
    assert json.loads(raw) == {"worker_error": "winsock_10048", "worker_stage": "poll"}
    worker = soak.Worker.__new__(soak.Worker)
    worker.messages = queue.Queue()
    worker.messages.put(raw)

    def broken_pipe(_):
        raise BrokenPipeError

    monkeypatch.setattr(worker, "send", broken_pipe)
    with pytest.raises(soak.SoakFailure, match="worker failure stage=poll code=winsock_10048"):
        worker.cycle()
