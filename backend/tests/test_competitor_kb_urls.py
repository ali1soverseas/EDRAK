import httpx

from edrak.knowledge.competitor_kb import Fetcher, html_to_page


def test_fetch_skips_a_malformed_ipv6_url_without_making_a_request():
    requests = []
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: requests.append(request))
    )
    try:
        fetcher = Fetcher(client)
        assert fetcher.fetch("https://[invalid/") is None
    finally:
        client.close()

    assert requests == []
    assert fetcher.issues["invalid-url"] == "invalid page URL"


def test_html_page_skips_malformed_links_and_keeps_readable_text():
    title, text, links = html_to_page(
        '<html><head><title>Vendor</title></head><body><main>'
        '<p>This readable page has enough content to remain useful.</p>'
        '<a href="https://[invalid/">bad link</a>'
        '<a href="/pricing">pricing</a>'
        "</main></body></html>",
        "https://vendor.example/",
    )

    assert title == "Vendor"
    assert "readable page" in text
    assert links == [("https://vendor.example/pricing", "pricing")]
