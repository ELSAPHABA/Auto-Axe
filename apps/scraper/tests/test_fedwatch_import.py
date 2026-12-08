"""The previously captured CN data may only be staged with fixed proof."""

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from autoaxe_scraper import fedwatch_import as importer

CAPTURED = datetime.fromisoformat("2026-12-07T15:57:24.161669+00:00")


def capture_directory(test_path: Path) -> Path | None:
    # The installed Docker test tree is /app/tests, not the source checkout.
    path = test_path.resolve()
    for parent in path.parents:
        if path.parent == parent / "apps" / "scraper" / "tests":
            return parent / ".phase0-cache"
    return None


@pytest.fixture
def capture_dir():
    directory = capture_directory(Path(__file__))
    if directory is None or not (directory / "fedwatch-cn-live-result.json").exists():
        pytest.skip("local actual CME capture not mounted")
    return directory


def test_capture_directory_is_layout_safe(tmp_path):
    checkout = tmp_path / "repo"
    assert (
        capture_directory(checkout / "apps" / "scraper" / "tests" / "test_fedwatch_import.py")
        == checkout / ".phase0-cache"
    )
    assert capture_directory(tmp_path / "app" / "tests" / "test_fedwatch_import.py") is None


def test_pinned_snapshot_valid_without_new_fetch(capture_dir):
    item, stamp = importer.pinned_capture(capture_dir, now=CAPTURED + timedelta(minutes=2))
    assert stamp == CAPTURED
    assert item["series_id"] == importer.SID
    assert len(item["details"]["meetings"]) == 8
    assert item["source_event_at"] is None
    assert item["automated_trading_allowed"] is False
    with pytest.raises(ValueError, match="expired"):
        importer.pinned_capture(capture_dir, now=CAPTURED + timedelta(days=2))


def test_immutable_proof_rejects_altered_capture(tmp_path, capture_dir):
    shutil.copy2(capture_dir / "fedwatch-cn-live-result.json", tmp_path)
    shutil.copy2(capture_dir / "fedwatch-cn-live-attempt.json", tmp_path)
    (tmp_path / "fedwatch-reference/daily").mkdir(parents=True)
    shutil.copy2(
        capture_dir / "fedwatch-reference/daily/2026-12-07.json",
        tmp_path / "fedwatch-reference/daily/2026-12-07.json",
    )
    target = tmp_path / "fedwatch-cn-live-result.json"
    target.write_bytes(target.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="digest mismatch"):
        importer.pinned_capture(tmp_path, now=CAPTURED + timedelta(minutes=2))


def test_only_broker_claim_heartbeat_quarantine_and_no_retry():
    now = datetime.now(UTC)
    sample = {"series_id": importer.SID, "value": "100.0"}
    job = {
        "job_id": str(uuid4()),
        "source_id": importer.SOURCE,
        "adapter_version": 1,
        "schema_version": 1,
        "params": {},
        "job_nonce": "nonce" * 5,
        "lease_token": "token" * 5,
        "deadline_at": (now + timedelta(minutes=2)).isoformat(),
        "lease_expires_at": (now + timedelta(seconds=30)).isoformat(),
        "permission_version": 4,
    }

    class Broker:
        def __init__(self, result):
            self.result = result
            self.requests = []

        def post(self, path, body):
            self.requests.append((path, body))
            if path.endswith("/claim"):
                return job
            if path.endswith("/heartbeat"):
                return {"status": "leased"}
            if path.endswith("/result"):
                return {"status": self.result}
            raise AssertionError(path)

    broker = Broker("quarantined")
    assert importer.stage_once(broker, sample) == ("quarantined", job["job_id"])
    assert [p for p, _ in broker.requests] == [
        "/internal/v1/scrape/jobs/claim",
        "/internal/v1/scrape/jobs/" + job["job_id"] + "/heartbeat",
        "/internal/v1/scrape/jobs/" + job["job_id"] + "/result",
    ]
    assert broker.requests[-1][1]["candidates"] == [sample]
    assert broker.requests[-1][1]["source_id"] == importer.SOURCE
    stamped = Broker("quarantined")
    original = {**sample, "details": {}}
    assert importer.stage_once(stamped, original, captured=now)[0] == "quarantined"
    assert stamped.requests[-1][1]["candidates"][0]["details"]["captured_at"] == now.isoformat()
    assert original["details"] == {}
    with pytest.raises(ValueError, match="expired or future"):
        importer.stage_once(stamped, original, captured=now - timedelta(days=2))
    assert importer.stage_once(Broker("duplicate"), sample)[0] == "duplicate"
    with pytest.raises(RuntimeError, match="quarantine"):
        importer.stage_once(Broker("promoted"), sample)


def test_no_scheduled_job_does_not_submit_candidates():
    calls = []

    class EmptyBroker:
        def post(self, path, body):
            calls.append(path)
            return None

    assert importer.stage_once(EmptyBroker(), {"value": "100"}) == (
        "no_scheduled_approved_job",
        None,
    )
    assert calls == ["/internal/v1/scrape/jobs/claim"]
