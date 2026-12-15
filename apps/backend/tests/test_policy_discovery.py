"""Pure policy discovery tests: synthetic documents only, no network or DB."""

from datetime import UTC, date, datetime

import pytest

from autoaxe.domain.policy_discovery import (
    MAX_CANDIDATES,
    MAX_INDEX_BYTES,
    MAX_LINKS,
    POLICY_INDEX_URLS,
    is_policy_document,
    parse_policy_index,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
FED = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20251210a.htm"
BOE = "https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes/2025/december-2025"
ECB = "https://www.ecb.europa.eu/press/pr/date/2025/html/ecb.mp251218~58b0e415a6.en.html"
BOE_LABEL = "Monetary Policy Summary and minutes — 17 December 2025"


def anchor(href, label):
    return f'<a href="{href}">{label}</a>'


def rss(*items):
    return (
        '<rss version="2.0"><channel>'
        + "".join(f"<item><title>{title}</title><link>{url}</link></item>" for title, url in items)
        + "</channel></rss>"
    ).encode()


def test_documented_index_urls_are_exact():
    assert POLICY_INDEX_URLS == {
        "fed": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
        "boe": "https://www.bankofengland.co.uk/rss/news",
        "ecb": "https://www.ecb.europa.eu/rss/press.html",
    }


def test_fed_newest_first_dedup_and_excludes_non_decisions():
    earlier = FED.replace("20251210", "20251029")
    links = [
        anchor(earlier, "FOMC statement"),
        anchor(FED, "Statement"),
        anchor("/newsevents/pressreleases/monetary20251210a.htm", "HTML"),
        anchor(FED.replace("20251210", "20260210"), "Statement"),
        anchor(FED.replace("a.htm", "b.htm"), "Statement"),
        anchor(FED.replace("20251210", "20250230"), "Statement"),
        anchor(FED.replace("20251210", "20251105"), "Minutes"),
        anchor(FED.replace("20251210", "20251106"), "FOMC statement — 7 November 2025"),
    ]
    assert parse_policy_index("fed", "".join(links).encode(), NOW) == (
        (date(2025, 12, 10), FED),
        (date(2025, 10, 29), earlier),
    )


@pytest.mark.parametrize(
    "href",
    [
        FED.replace("https:", "http:"),
        FED.replace("www.federalreserve.gov", "127.0.0.1"),
        FED.replace("www.federalreserve.gov", "www.federalreserve.gov.evil.test"),
        FED.replace("www.federalreserve.gov", "www.federalreserve.gov@evil.test"),
        FED.replace("www.federalreserve.gov", "www.federalreserve.gov:443"),
        FED.removeprefix("https:"),
        FED.replace("https://", "https:/"),
        FED + "?x=1",
        FED + "#x",
        FED.replace("pressreleases", "pressreleases/../pressreleases"),
        FED.replace("monetary", "%6donetary"),
        FED.replace("pressreleases/", "pressreleases\\"),
        " " + FED,
        FED.replace("monetary", "monetary\n"),
        "javascript:alert(1)",
    ],
)
def test_untrusted_link_forms_never_become_candidates(href):
    with pytest.raises(ValueError, match="no recognized"):
        parse_policy_index("fed", anchor(href, "Statement").encode(), NOW)


def test_ignores_base_template_and_ambiguous_href():
    html = (
        '<base href="https://evil.test/">'
        + anchor("/newsevents/pressreleases/monetary20251210a.htm", "Statement")
        + "<template>"
        + anchor(FED.replace("20251210", "20251105"), "Statement")
        + "</template>"
        + f'<a href="{FED}" href="{FED.replace("20251210", "20251106")}">Statement</a>'
    )
    assert parse_policy_index("fed", html.encode(), NOW) == ((date(2025, 12, 10), FED),)


@pytest.mark.parametrize(
    "label",
    [
        "Monetary Policy Summary and minutes — December 2025",
        "Monetary Policy Summary and minutes — 17 November 2025",
        "Monetary Policy Summary and minutes — 17 December 2025 / 18 December 2025",
        "Monetary Policy Summary and minutes — 32 December 2025",
        "Monetary Policy Summary and minutes — published 17 December 2025",
        "Monetary Policy Summary and minutes — effective 17 December 2025",
        "Speech — 17 December 2025",
    ],
)
def test_boe_requires_explicit_unambiguous_day_not_month_or_release_time(label):
    with pytest.raises(ValueError, match="no recognized"):
        parse_policy_index("boe", anchor(BOE, label).encode(), NOW)


def test_boe_exact_date_and_conflicting_dates_for_one_url():
    assert parse_policy_index("boe", anchor(BOE, BOE_LABEL).encode(), NOW) == (
        (date(2025, 12, 17), BOE),
    )
    with pytest.raises(ValueError, match="conflicting"):
        parse_policy_index(
            "boe",
            (anchor(BOE, BOE_LABEL) + anchor(BOE, BOE_LABEL.replace("17", "18"))).encode(),
            NOW,
        )


def test_ecb_rss_exact_document_identity_and_no_publication_timestamp_inference():
    raw = rss(
        ("Monetary policy decisions", ECB),
        ("Monetary policy decisions", ECB),
        ("Speech", "https://www.ecb.europa.eu/press/key/date/2025/html/example.en.html"),
    )
    assert parse_policy_index("ecb", raw, NOW) == ((date(2025, 12, 18), ECB),)
    with pytest.raises(ValueError, match="conflicting"):
        parse_policy_index(
            "ecb",
            rss(
                ("Monetary policy decisions", ECB),
                ("Monetary policy decisions", ECB.replace("58b0e415a6", "abcdef0123")),
            ),
            NOW,
        )


def test_ecb_valid_general_press_feed_can_have_no_decision_items():
    # A short rolling press feed need not include the last monetary decision.
    raw = rss(("Speech", "https://www.ecb.europa.eu/press/key/date/2025/html/example.en.html"))
    assert parse_policy_index("ecb", raw, NOW) == ()


@pytest.mark.parametrize(
    ("title", "url"),
    [
        ("Speech", ECB),
        ("Monetary policy decisions", ECB.replace("2025/html", "2024/html")),
        ("Monetary policy decisions", ECB.replace("www.ecb.europa.eu", "evil.test")),
        ("Monetary policy decisions", ECB + "?x=1"),
        ("Monetary policy decisions", "not-a-document"),
    ],
)
def test_ecb_recognized_decision_identity_mismatch_is_not_successful_empty_feed(title, url):
    with pytest.raises(ValueError, match="identity mismatch"):
        parse_policy_index("ecb", rss((title, url)), NOW)


@pytest.mark.parametrize(
    "raw",
    [
        b'<!DOCTYPE rss [<!ENTITY e SYSTEM "file:///etc/passwd">]><rss><channel>&e;</channel></rss>',
        b"<!DOCTYPE rss><rss><channel/></rss>",
        b"<rss><channel><item><title>x</title><link></item></channel></rss>",
        b'<html><a href="https://evil.test/">Monetary policy decisions</a></html>',
        b"<rss><channel/><channel/></rss>",
        b'<rss version="2.0"><channel/></rss>',
        b'<rss version="2.0"><channel><item><title>Speech</title></item></channel></rss>',
        b'<rss version="2.0"><channel><item><title>Speech</title><link/></item></channel></rss>',
    ],
)
def test_ecb_invalid_xml_or_unsupported_format_fails_closed(raw):
    with pytest.raises(ValueError):
        parse_policy_index("ecb", raw, NOW)


def test_ecb_rejects_alternate_encoding_and_wrong_rss_version():
    valid = rss(("Monetary policy decisions", ECB))
    with pytest.raises(ValueError):
        parse_policy_index("ecb", valid.decode().encode("utf-16-le"), NOW)
    with pytest.raises(ValueError):
        parse_policy_index("ecb", valid.replace(b'version="2.0"', b'version="1.0"'), NOW)


def test_discovery_bounds_and_malformed_markup():
    for raw in (
        b"",
        b"x" * (MAX_INDEX_BYTES + 1),
        b"\xff",
        b'<a href="x">',
        b'<a href="x"><a href="y">nested</a></a>',
        b"<template>unclosed",
    ):
        with pytest.raises(ValueError):
            parse_policy_index("fed", raw, NOW)
    with pytest.raises(ValueError, match="oversized"):
        parse_policy_index("fed", (anchor(FED, "Statement") * (MAX_LINKS + 1)).encode(), NOW)
    links = []
    from datetime import timedelta

    for i in range(MAX_CANDIDATES + 1):
        day = date(2025, 1, 1) + timedelta(days=i)
        links.append(anchor(FED.replace("20251210", day.strftime("%Y%m%d")), "Statement"))
    with pytest.raises(ValueError, match="candidate limit"):
        parse_policy_index("fed", "".join(links).encode(), NOW)
    with pytest.raises(ValueError):
        parse_policy_index("boj", b"", NOW)
    with pytest.raises(ValueError):
        parse_policy_index("fed", anchor(FED, "Statement").encode(), datetime(2026, 1, 1))


@pytest.mark.parametrize(
    ("source", "url", "day", "body"),
    [
        (
            "fed",
            FED,
            date(2025, 12, 10),
            "December 10, 2025\nFederal Reserve issues FOMC statement\n"
            "The Committee maintained the federal funds rate.",
        ),
        (
            "boe",
            BOE,
            date(2025, 12, 17),
            "17 December 2025\nMonetary Policy Summary and minutes\n"
            "The Committee maintained Bank Rate.",
        ),
        (
            "ecb",
            ECB,
            date(2025, 12, 18),
            "18 December 2025\nMonetary policy decisions\n"
            "The deposit facility rate remains unchanged.",
        ),
    ],
)
def test_document_identity_requires_matching_url_date_heading_and_rate_context(
    source, url, day, body
):
    assert is_policy_document(source, body, url, day)
    assert not is_policy_document(source, "", url, day)
    assert not is_policy_document(source, "Fixture document", url, day)
    assert not is_policy_document(source, body, url + "?q=1", day)
    assert not is_policy_document(source, body, url, date(2024, 1, 1))
    assert not is_policy_document(source, body.split("\n", 1)[1], url, day)
    assert not is_policy_document(source, body.rsplit("\n", 1)[0], url, day)
    day_line, title, context = body.split("\n")
    unrelated = f"{day_line}\nCommentary on {title}\n{context}"
    assert not is_policy_document(source, unrelated, url, day)
    assert not is_policy_document(source, "1 January 2024\n" + body, url, day)
    assert not is_policy_document(source, body + "\x00", url, day)


def test_fed_and_ecb_press_identity_after_navigation_preamble():
    # Synthetic navigation, not a stored provider page. Actual public Fed
    # rendered text had no title/date within the former 1500-character limit.
    navigation = "Navigation item with irrelevant menu text\n\n" * 100
    for source, url, day, header, context in (
        (
            "fed",
            FED,
            date(2025, 12, 10),
            "December 10, 2025\n\nFederal Reserve issues FOMC statement",
            "For release at 2:00 p.m. EST\n\nThe federal funds rate is unchanged.",
        ),
        (
            "ecb",
            ECB,
            date(2025, 12, 18),
            "Monetary policy decisions\n\n18 December 2025",
            "The deposit facility rate is unchanged.",
        ),
    ):
        body = f"{navigation}{header}\n\n{context}"
        assert is_policy_document(source, body, url, day)
        assert not is_policy_document(source, f"{header}\n{body}", url, day)
        # A date far from the heading cannot establish the document identity.
        date_line, title = (
            header.split("\n\n") if source == "fed" else reversed(header.split("\n\n"))
        )
        assert not is_policy_document(
            source, f"{date_line}\n{navigation}{title}\n{context}", url, day
        )
        # A substantive rate mention preceding rather than following the heading fails.
        assert not is_policy_document(source, f"{context}\n{navigation}{header}", url, day)


def test_ecb_undated_navigation_heading_does_not_hide_dated_release():
    # Synthetic equivalent of the observed ECB navigation and release headings.
    nav = "Monetary policy decisions\n" + "Navigation menu\n" * 20
    release = "Monetary policy decisions\n18 December 2025\nDeposit facility rate unchanged."
    day = date(2025, 12, 18)
    assert is_policy_document("ecb", nav + release, ECB, day)
    # Undated headings alone cannot qualify; nor can conflicting dated headings.
    assert not is_policy_document("ecb", nav + "Deposit facility rate unchanged.", ECB, day)
    assert not is_policy_document("ecb", release + "\n" + release, ECB, day)
    assert not is_policy_document(
        "ecb", release.replace("18 December", "17 December") + "\n" + nav + release, ECB, day
    )
    assert not is_policy_document(
        "ecb",
        nav + "Monetary policy decisions\n18 December 2025\n17 December 2025\n"
        "Deposit facility rate unchanged.",
        ECB,
        day,
    )
    assert not is_policy_document(
        "ecb",
        "Deposit facility rate unchanged.\n" + nav + "Monetary policy decisions\n18 December 2025",
        ECB,
        day,
    )
