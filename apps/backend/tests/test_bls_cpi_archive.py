"""Synthetic vintage qualification; no external I/O or real source grants."""

import json
from datetime import UTC, datetime

import pytest

from autoaxe.domain.bls_cpi_archive import MAX_BYTES, qualify_cpi_archive
from autoaxe.entrypoints import bls_cpi_archive_audit

URL = "https://www.bls.gov/news.release/archives/cpi_07142026.htm"
RECEIVED = datetime(2026, 7, 15, tzinfo=UTC)
HTML = """
<h1>Consumer Price Index News Release</h1><pre>
Transmission of material in this release is embargoed until
8:30 a.m. (ET) Tuesday, July 14, 2026 USDL-26-9999

CONSUMER PRICE INDEX - JUNE 2026</pre>
<table><caption>Table A. Percent changes</caption>
<tr><th>All items</th><td>0.9</td></tr></table>
<table><caption>Table 1. Consumer Price Index for All Urban Consumers (CPI-U):
U.S. city average, by expenditure category, June 2026 [1982-84=100, unless otherwise noted]
</caption>
<tr><th id="idx" colspan="3">Unadjusted indexes</th>
<th id="pct" colspan="2">Unadjusted percent change</th></tr>
<tr><th id="prior" headers="idx">Jun.<br>2025</th>
<th id="month" headers="idx">Jun.<br>2026</th>
<th id="change" headers="pct">Jun.<br>2026</th></tr>
<tr><th id="all">All items</th>
<td headers="all idx prior">300.001</td><td headers="all idx month">311.234</td>
<td headers="all pct change">3.7</td></tr>
</table>
"""


def qualify(html=HTML, url=URL, received=RECEIVED):
    return qualify_cpi_archive(html.encode(), url, received)


def test_exact_unadjusted_index_not_percent_or_previous_year():
    result = qualify()
    assert result["observation_month"] == "2026-06"
    assert result["series_id"] == "CUUR0000SA0"
    assert result["archived_index"] == "311.234"
    assert result["printed_embargo_utc"] == "2026-07-14T12:30:00+00:00"
    assert result["received_at_utc"] == RECEIVED.isoformat()
    assert result["released_at"] is result["first_seen_at"] is result["available_at"] is None
    assert not result["promotion_authorized"] and not result["finality_verified"]


def test_winter_et_and_distinct_release_month():
    html = (
        HTML.replace("Tuesday, July 14", "Thursday, January 15")
        .replace("JUNE 2026", "DECEMBER 2025")
        .replace("June 2026", "December 2025")
        .replace("Jun.<br>2025", "Dec.<br>2024")
        .replace("Jun.<br>2026", "Dec.<br>2025")
    )
    result = qualify(html, URL.replace("07142026", "01152026"))
    assert result["printed_embargo_utc"] == "2026-01-15T13:30:00+00:00"
    assert result["observation_month"] == "2025-12"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Tuesday, July 14", "Monday, July 14"),
        ("July 14", "July 15"),
        ("USDL-26-9999", "USDL-25-9999"),
        ("CONSUMER PRICE INDEX - JUNE", "CONSUMER PRICE INDEX - JULY"),
        ("June 2026 [1982-84", "June 2026 [1990"),
        ("U.S. city average", "Regional average"),
        ("Unadjusted indexes", "Seasonally adjusted indexes"),
        ('headers="idx">Jun.<br>2026', 'headers="pct">Jun.<br>2026'),
        ('headers="all idx month"', 'headers="all pct month"'),
        ('id="prior"', 'id="month"'),
        ("311.234", "-"),
        ("311.234", "0.000"),
        ("311.234", "3.7"),
        ("All items</th>\n<td headers", "Food</th>\n<td headers"),
        ("</table>\n", ""),
    ],
)
def test_ambiguous_or_mismatched_evidence_fails(old, new):
    with pytest.raises(ValueError):
        qualify(HTML.replace(old, new))


def test_duplicate_qualifying_table_and_header_rejected():
    with pytest.raises(ValueError):
        qualify(HTML + HTML[HTML.index("<table><caption>Table 1.") :])
    with pytest.raises(ValueError):
        qualify(HTML.replace('id="prior"', 'id="month"'))


@pytest.mark.parametrize(
    "url",
    [
        URL + "?x=1",
        URL.replace("https:", "http:"),
        URL.replace("www.bls.gov", "www.bls.gov.evil.test"),
        URL.replace("07142026", "07152026"),
    ],
)
def test_untrusted_or_wrong_archive_url(url):
    with pytest.raises(ValueError):
        qualify(url=url)


def test_future_naive_oversized_and_non_utf8_rejected():
    with pytest.raises(ValueError):
        qualify(received=datetime(2026, 7, 14, 12, 29, tzinfo=UTC))
    with pytest.raises(ValueError):
        qualify(received=datetime(2026, 7, 15))
    with pytest.raises(ValueError):
        qualify_cpi_archive(b"x" * (MAX_BYTES + 1), URL, RECEIVED)
    with pytest.raises(UnicodeError):
        qualify_cpi_archive(b"\xff", URL, RECEIVED)


def test_offline_cli_qualifies_only_explicit_local_artifact(tmp_path, monkeypatch, capsys):
    archive = tmp_path / "synthetic.htm"
    archive.write_bytes(HTML.encode("utf-8"))
    monkeypatch.setattr(
        "sys.argv",
        [
            "audit",
            "--archive-file",
            str(archive),
            "--source-url",
            URL,
            "--received-at",
            RECEIVED.isoformat(),
        ],
    )
    bls_cpi_archive_audit.main()
    output = json.loads(capsys.readouterr().out)
    assert output == qualify()
    archive.write_bytes(b"untrusted private content")
    with pytest.raises(SystemExit, match="invalid evidence"):
        bls_cpi_archive_audit.main()
    assert capsys.readouterr().out == ""
