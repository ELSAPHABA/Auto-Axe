"""CME rendering deadline must match the bounded headless browser worker."""

from datetime import timedelta

from autoaxe.application.scrape_broker import scrape_deadline_window


def test_fedwatch_15_minute_job_deadline_only_applies_to_direct_cme():
    assert scrape_deadline_window("cme_fedwatch") == timedelta(minutes=15)
    for source in ("cnn", "toss", "dramexchange", "cme_fedwatch_archive"):
        assert scrape_deadline_window(source) == timedelta(minutes=5)
