"""Deterministic issuer discovery contract; no provider traffic or approval."""

from xml.sax.saxutils import escape

import pytest

from autoaxe.domain.issuer_discovery import (
    IR_INDEX_URL,
    MAX_INDEX_BYTES,
    MAX_ITEMS,
    MAX_RELEASES,
    is_ir_document,
    parse_ir_index,
)


def release(quarter: str = "third", year: int = 2026) -> tuple[str, str]:
    return (
        f"NVIDIA Announces Financial Results for {quarter.title()} Quarter Fiscal {year}",
        "https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-"
        f"{quarter}-quarter-fiscal-{year}",
    )


def item(title: str, link: str) -> str:
    return f"<item><title>{escape(title)}</title><link>{escape(link)}</link></item>"


def rss(*items: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>'
        + "".join(items)
        + "</channel></rss>"
    ).encode()


def test_exact_documented_feed_and_deduplicated_fiscal_order():
    assert IR_INDEX_URL == "https://nvidianews.nvidia.com/cats/press_release.xml"
    q3, q4, prior = release(), release("fourth"), release("fourth", 2025)
    raw = rss(
        item(*q3),
        item("NVIDIA Announces New Products", "https://nvidianews.nvidia.com/news/new-product"),
        item(*prior),
        item(*q4),
        item(*q3),
    )
    assert parse_ir_index(raw) == (q4[1], q3[1], prior[1])


def test_non_earnings_documents_excluded_without_inferred_release():
    assert (
        parse_ir_index(
            rss(
                item("NVIDIA Earnings Call", "https://investor.nvidia.com/rss/event.aspx"),
                item("SEC filing", "https://www.sec.gov/Archives/fixture.htm"),
                item(
                    "Another Company Announces Financial Results for Third Quarter Fiscal 2026",
                    "https://example.test/news/earnings",
                ),
            )
        )
        == ()
    )


@pytest.mark.parametrize("suffix", ["?tracking=1", "#section", "/", ".pdf", "\n", "%20"])
def test_noncanonical_link_rejected(suffix: str):
    title, url = release()
    with pytest.raises(ValueError, match="identity mismatch"):
        parse_ir_index(rss(item(title, url + suffix)))


@pytest.mark.parametrize(
    "replacement",
    [
        "http://nvidianews.nvidia.com",
        "https://nvidianews.nvidia.com.evil.test",
        "https://nvidianews.nvidia.com@evil.test",
        "https://nvidianews.nvidia.com:443",
        "https://NVIDIANEWS.nvidia.com",
        "",
    ],
)
def test_noncanonical_authority_rejected(replacement: str):
    title, url = release()
    with pytest.raises(ValueError, match="identity mismatch"):
        parse_ir_index(rss(item(title, url.replace("https://nvidianews.nvidia.com", replacement))))


def test_title_url_identity_conflicts_fail_closed():
    title, url = release()
    for wrong_title in (release("second")[0], release("third", 2025)[0], "NVIDIA Earnings Call"):
        with pytest.raises(ValueError, match="identity mismatch"):
            parse_ir_index(rss(item(title, url), item(wrong_title, url)))
    with pytest.raises(ValueError, match="ambiguous issuer RSS field"):
        parse_ir_index(
            rss(f"<item><title>{title}</title><link>{url}</link><link>{url}</link></item>")
        )


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\xff",
        b"<rss>",
        b"<html></html>",
        b"<rss version='2.0'><channel/></rss>",
        b"<!DOCTYPE rss [<!ENTITY x 'title'>]><rss version='2.0'><channel/></rss>",
        b"<!DOCTYPE rss SYSTEM 'file:///no-fetch'><rss version='2.0'><channel/></rss>",
        b"<rss version='2.0'><channel><item>"
        b"<title>&unknown;</title><link>x</link></item></channel></rss>",
    ],
)
def test_malformed_or_unsafe_xml(raw: bytes):
    with pytest.raises(ValueError):
        parse_ir_index(raw)


def test_size_item_release_and_field_bounds():
    title, url = release()
    with pytest.raises(ValueError, match="size"):
        parse_ir_index(b"x" * (MAX_INDEX_BYTES + 1))
    with pytest.raises(ValueError, match="item limit"):
        parse_ir_index(rss(*([item(title, url)] * (MAX_ITEMS + 1))))
    with pytest.raises(ValueError, match="release limit"):
        parse_ir_index(rss(*(item(*release("first", 2000 + i)) for i in range(MAX_RELEASES + 1))))
    with pytest.raises(ValueError, match="invalid issuer RSS field"):
        parse_ir_index(rss(item("x" * 513, url)))


def test_document_identity_is_not_guidance_or_publication_inference():
    title, url = release()
    text = title + "\n\nSynthetic quarterly revenue results body, not a reviewed value."
    assert is_ir_document(text, url)
    assert is_ir_document("Navigation\n\n" + text, url)
    assert not is_ir_document(title, url)
    assert not is_ir_document(title + "\n\nNavigation menu", url)
    assert not is_ir_document("", url)
    assert not is_ir_document("Other press release\n\nSee " + title, url)
    assert not is_ir_document(text, release("second")[1])
    assert not is_ir_document(text, release("third", 2025)[1])
    assert not is_ir_document(text, url + "?x=1")
    assert not is_ir_document(text + "\n\n" + release("fourth")[0], url)
    assert not is_ir_document(text + "\x00", url)
    assert not is_ir_document(text + "x" * MAX_INDEX_BYTES, url)
