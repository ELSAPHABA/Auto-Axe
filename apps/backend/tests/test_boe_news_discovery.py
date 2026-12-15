"""Synthetic BoE RSS and meeting-date capture tests; no provider or DB I/O."""

import hashlib
from datetime import UTC, date, datetime
from unittest.mock import Mock
from xml.sax.saxutils import escape

import httpx
import pytest

from autoaxe.adapters.official_documents import capture_boe_discovered, render_html
from autoaxe.application.document_scheduler import _revision_scope, _scan_boe_news
from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.domain.policy_discovery import (
    POLICY_INDEX_URLS,
    boe_document_day,
    parse_boe_news_index,
)

NOW = datetime(2025, 12, 19, tzinfo=UTC)
URL = "https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes/2025/december-2025"
OLDER = URL.replace("december", "november")
FUTURE = URL.replace("2025", "2026").replace("december", "january")
TITLE = "Bank Rate maintained - December 2025 Monetary Policy Summary and Minutes"
DAY = "2025-12-17"
BODY = (
    b"<h1>Monetary policy summary and minutes</h1>"
    b"<p>Published on 18 December 2025</p>"
    b"<h2>Monetary Policy Summary, December 2025</h2>"
    b"<p>At its meeting ending on 17 December 2025, the Monetary Policy Committee "
    b"voted to maintain Bank Rate.</p>"
    b"<h2>Minutes of the Monetary Policy Committee meeting ending on 17 December 2025</h2>"
)


def rss(*items):
    return (
        '<rss version="2.0"><channel>'
        + "".join(
            f"<item><title>{escape(title)}</title><link>{escape(url)}</link>"
            f"<pubDate>{escape(pub)}</pubDate></item>"
            for title, url, pub in items
        )
        + "</channel></rss>"
    ).encode()


INDEX = rss((TITLE, URL, "Thu, 18 Dec 2025 12:00:00 GMT"))


def test_news_rss_month_url_order_duplicate_future_and_publication_date():
    data = rss(
        (TITLE.replace("December", "November"), OLDER, "different date"),
        (TITLE, URL, "not a meeting date"),
        (TITLE, URL, "another publication date"),
        (TITLE.replace("December 2025", "January 2026"), FUTURE, "future"),
        ("Speech", "https://www.bankofengland.co.uk/speech/example", "ignored"),
    )
    assert parse_boe_news_index(data, NOW) == (URL, OLDER)
    assert parse_boe_news_index(rss(("Speech", "https://example.org", "ignored")), NOW) == ()
    assert (
        parse_boe_news_index(
            rss((TITLE.replace("December 2025", "January 2026"), FUTURE, "ignored")), NOW
        )
        == ()
    )


def test_noncanonical_zero_padded_year_rejected_before_body_network():
    # Existing explicit URL/date validator does not accept leading-zero years.
    # URL-first discovery must enforce the same path contract before any GET.
    url = URL.replace("2025", "0001")
    title = TITLE.replace("2025", "0001")
    with pytest.raises(ValueError):
        parse_boe_news_index(rss((title, url, "ignored")), NOW)
    requests = []
    with make_client(requests) as client:
        with pytest.raises(ValueError):
            capture_boe_discovered(client, url, lambda: None, clock=lambda: NOW)
    assert requests == []


@pytest.mark.parametrize(
    "href",
    [
        URL.replace("https:", "http:"),
        URL.replace("www.bankofengland.co.uk", "www.bankofengland.co.uk.evil.test"),
        URL.replace("www.bankofengland.co.uk", "www.bankofengland.co.uk@evil.test"),
        URL.replace("www.bankofengland.co.uk", "www.bankofengland.co.uk:443"),
        URL.removeprefix("https:"),
        URL + "?q=1",
        URL + "#x",
        URL.replace("december", "%64ecember"),
        URL.replace("/2025/", "/2024/"),
        " " + URL,
        URL.replace("december", "december\n"),
    ],
)
def test_recognized_untrusted_news_links_fail_closed(href):
    with pytest.raises(ValueError):
        parse_boe_news_index(rss((TITLE, href, "ignored")), NOW)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"<rss>",
        b'<rss version="2.0"><channel/></rss>',
        INDEX.replace(b"2.0", b"1.0"),
        INDEX.replace(b"</title>", b"</title><title>duplicate</title>"),
        b"<!DOCTYPE rss>" + INDEX,
        INDEX.replace(b"December 2025", b"November 2025"),
        INDEX.replace(b"Monetary Policy Summary and Minutes", b"Speech"),
        INDEX.decode().encode("utf-16-le"),
    ],
)
def test_invalid_or_conflicting_index(raw):
    with pytest.raises(ValueError):
        parse_boe_news_index(raw, NOW)


def test_body_identity_requires_both_matching_meeting_dates_not_publication():
    assert boe_document_day(render_html(BODY.decode()), URL) == date(2025, 12, 17)
    changed_publication = BODY.replace(b"Published on 18", b"Published on 19")
    assert boe_document_day(render_html(changed_publication.decode()), URL) == date(2025, 12, 17)


@pytest.mark.parametrize(
    "raw",
    [
        BODY.replace(b"December 2025</h2>", b"November 2025</h2>", 1),
        BODY.replace(b"ending on 17", b"ending on 18", 1),
        BODY.replace(b"17 December 2025", b"32 December 2025"),
        BODY.replace(b"17 December 2025", b"17 November 2025"),
        BODY.replace(b"voted to maintain Bank Rate", b"discussed the economy"),
        BODY.replace(b"At its meeting ending on", b"Published on"),
        BODY.split(b"<h2>Minutes")[0],
        BODY + b"<h2>Monetary Policy Summary, November 2025</h2>",
        BODY
        + b"<h2>Minutes of the Monetary Policy Committee meeting ending on 17 December 2025</h2>",
    ],
)
def test_missing_ambiguous_or_conflicting_body_identity(raw):
    with pytest.raises(ValueError):
        boe_document_day(render_html(raw.decode()), URL)


def make_client(requests, *, index=INDEX, body=BODY, index_status=200, body_status=200):
    def respond(request):
        url = str(request.url)
        requests.append(url)
        assert request.headers["accept-encoding"] == "identity"
        if url == POLICY_INDEX_URLS["boe"]:
            return httpx.Response(
                index_status, stream=httpx.ByteStream(index), headers={"content-type": "text/xml"}
            )
        assert url in (URL, OLDER)
        return httpx.Response(
            body_status, stream=httpx.ByteStream(body), headers={"content-type": "text/html"}
        )

    return httpx.Client(
        transport=httpx.MockTransport(respond), trust_env=False, follow_redirects=False
    )


def test_capture_uses_actual_meeting_day_and_raw_hash_review_required():
    requests = []
    permits = []
    with make_client(requests) as client:
        item = capture_boe_discovered(client, URL, lambda: permits.append(1), clock=lambda: NOW)
    assert requests == [URL] and len(permits) == 2
    assert item.document_key == DAY and item.source_url == URL and item.source_id == "boe"
    assert item.raw_sha256 == hashlib.sha256(BODY).hexdigest()
    assert item.captured_at == NOW and item.candidate is None
    assert item.parse_status == "review_required"


def test_future_month_no_fetch_and_future_meeting_day_no_capture():
    requests = []
    with make_client(requests, body=BODY.replace(b"17 December", b"20 December")) as client:
        with pytest.raises(ValueError, match="future"):
            capture_boe_discovered(client, FUTURE, lambda: None, clock=lambda: NOW)
        assert requests == []
        with pytest.raises(OfficialSourceError, match="identity mismatch"):
            capture_boe_discovered(client, URL, lambda: None, clock=lambda: NOW)
    assert requests == [URL]


def mock_conn(*results):
    conn = Mock()
    conn.execute.side_effect = [Mock(**result) for result in results]
    return conn


def scan(conn, client, *, recheck=False):
    return _scan_boe_news(
        conn, client, 7, NOW, lambda: None, lambda: NOW, recheck_revisions=recheck
    )


def test_url_first_unseen_before_revision_and_at_most_one_body():
    requests = []
    index = rss(
        (TITLE, URL, "ignored"),
        (TITLE.replace("December", "November"), OLDER, "ignored"),
    )
    conn = mock_conn(
        {"fetchall.return_value": [("2025-11-19", OLDER)]}, {"fetchall.return_value": []}
    )
    with make_client(requests, index=index) as client:
        item = scan(conn, client, recheck=True).capture
    assert requests == [POLICY_INDEX_URLS["boe"], URL]
    assert item is not None and item.document_key == DAY
    assert conn.execute.call_args_list[0].args[1] == (7, [URL, OLDER], 7, [URL, OLDER])
    assert conn.execute.call_args_list[1].args[1] == (7, DAY, URL)


def test_known_url_default_no_body_and_empty_feed_no_db():
    requests = []
    conn = mock_conn({"fetchall.return_value": [(DAY, URL)]})
    with make_client(requests) as client:
        assert scan(conn, client).capture is None
    assert requests == [POLICY_INDEX_URLS["boe"]]
    conn = mock_conn()
    requests.clear()
    with make_client(requests, index=rss(("Speech", "https://example.org", "ignored"))) as client:
        assert scan(conn, client, recheck=True).capture is None
    assert requests == [POLICY_INDEX_URLS["boe"]]
    conn.execute.assert_not_called()


@pytest.mark.parametrize("existing_hash", [True, False])
def test_revision_current_url_and_raw_hash_dedup(existing_hash):
    requests = []
    conn = mock_conn(
        {"fetchall.return_value": [(DAY, URL)]},
        {"fetchone.return_value": None},
        {"fetchall.return_value": [(DAY, URL)]},
        {"fetchone.return_value": (1,) if existing_hash else None},
    )
    with make_client(requests) as client:
        result = scan(conn, client, recheck=True)
    assert requests == [POLICY_INDEX_URLS["boe"], URL]
    assert result.scope == _revision_scope(URL)
    assert (result.capture is None) == existing_hash
    assert conn.execute.call_args_list[-1].args[1] == (
        "boe",
        7,
        DAY,
        URL,
        hashlib.sha256(BODY).hexdigest(),
    )


@pytest.mark.parametrize(
    "rows",
    [
        [(DAY, URL), ("2025-12-18", URL)],
        [(DAY, URL), (DAY, OLDER)],
    ],
)
def test_existing_date_url_conflict_rejects_before_body(rows):
    requests = []
    conn = mock_conn({"fetchall.return_value": rows})
    with make_client(requests) as client:
        with pytest.raises(OfficialSourceError, match="conflicting policy"):
            scan(conn, client)
    assert requests == [POLICY_INDEX_URLS["boe"]]


@pytest.mark.parametrize(
    "conflicting",
    [
        ("2025-12-18", URL),
        (DAY, OLDER),
    ],
)
def test_body_derived_date_conflict_rejects_both_directions(conflicting):
    requests = []
    conn = mock_conn({"fetchall.return_value": []}, {"fetchall.return_value": [conflicting]})
    with make_client(requests) as client:
        with pytest.raises(OfficialSourceError, match="conflicting policy"):
            scan(conn, client)
    assert requests == [POLICY_INDEX_URLS["boe"], URL]


@pytest.mark.parametrize(
    "index_status,body_status,index,body,body_requested",
    [
        (302, 200, INDEX, BODY, False),
        (429, 200, INDEX, BODY, False),
        (200, 200, b"<bad>", BODY, False),
        (200, 403, INDEX, BODY, True),
        (200, 302, INDEX, BODY, True),
        (200, 200, INDEX, b"<h1>unrelated</h1>", True),
    ],
)
def test_partial_failure_no_fallback_or_retry(
    index_status, body_status, index, body, body_requested
):
    requests = []
    conn = mock_conn({"fetchall.return_value": []})
    with make_client(
        requests, index=index, body=body, index_status=index_status, body_status=body_status
    ) as client:
        with pytest.raises(OfficialSourceError):
            scan(conn, client)
    assert requests == [POLICY_INDEX_URLS["boe"]] + ([URL] if body_requested else [])
