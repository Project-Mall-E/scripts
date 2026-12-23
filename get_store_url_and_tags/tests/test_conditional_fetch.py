"""Skip unchanged pages: sitemap lastmod, and ETag / Last-Modified for plain HTTP."""

import time
from unittest.mock import patch

from get_store_url_and_tags.discovery.sitemap import SitemapDiscovery
from get_store_url_and_tags.models.store import StoreDefinition
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard

SITEMAP = """<?xml version="1.0"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://a.com/c/shirts</loc><lastmod>2026-12-01</lastmod></url>
  <url><loc>https://a.com/c/pants</loc></url>
  <url><loc>https://a.com/c/hats</loc><lastmod>2026-12-05T10:30:00+00:00</lastmod></url>
</urlset>"""


def test_sitemap_entries_keep_lastmod_when_present():
    entries = SitemapDiscovery()._parse_sitemap_entries(SITEMAP)
    assert entries == [
        ("https://a.com/c/shirts", "2026-12-01"),
        ("https://a.com/c/pants", None),
        ("https://a.com/c/hats", "2026-12-05T10:30:00+00:00"),
    ]


async def test_discover_fills_lastmod_on_discovered_urls():
    discovery = SitemapDiscovery()

    async def fake_fetch(url):
        return SITEMAP if url.endswith("/sitemap.xml") else None

    store = StoreDefinition(name="A", homepage="https://a.com", domain="a.com")
    with patch.object(discovery, "_fetch_sitemap", side_effect=fake_fetch):
        found = {u.url: u.lastmod for u in await discovery.discover(store)}
    assert found.get("https://a.com/c/shirts") == "2026-12-01"
    assert found.get("https://a.com/c/pants") is None


def test_unchanged_category_is_skipped_and_counted(tmp_path):
    guard = CrawlGuard(state_path=tmp_path / "s.json")
    url = "https://a.com/c/shirts"
    assert not guard.should_skip_unchanged("A", url, "2026-12-01")  # never fetched
    guard.mark_category_fetched(url)
    assert guard.should_skip_unchanged("A", url, "2026-12-01")
    assert guard.should_skip_unchanged("A", url, "2026-12-01T00:00:00Z")
    assert guard.counts["A"].skipped == 2


def test_changed_or_unreadable_lastmod_is_fetched(tmp_path):
    guard = CrawlGuard(state_path=tmp_path / "s.json")
    url = "https://a.com/c/shirts"
    guard.mark_category_fetched(url)
    tomorrow = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 2 * 86400))
    assert not guard.should_skip_unchanged("A", url, tomorrow)
    assert not guard.should_skip_unchanged("A", url, "not a date")
    assert not guard.should_skip_unchanged("A", url, None)
    assert guard.counts.get("A") is None or guard.counts["A"].skipped == 0


def test_old_fetch_is_not_trusted_past_recent_days(tmp_path):
    path = tmp_path / "s.json"
    first = CrawlGuard(state_path=path, recent_days=7)
    url = "https://a.com/c/shirts"
    first.mark_category_fetched(url)
    first.save_state()
    again = CrawlGuard(state_path=path, recent_days=7)
    assert again.should_skip_unchanged("A", url, "2026-12-01")
    with patch("time.time", return_value=time.time() + 8 * 86400):
        assert not again.should_skip_unchanged("A", url, "2026-12-01")


def test_validators_and_text_survive_in_state_file(tmp_path):
    path = tmp_path / "s.json"
    guard = CrawlGuard(state_path=path)
    url = "https://a.com/sitemap.xml"
    assert guard.conditional_headers(url) == {}
    guard.remember_http(
        url, {"ETag": '"v1"', "Last-Modified": "Mon, 01 Dec 2026 00:00:00 GMT"}, SITEMAP
    )
    guard.save_state()
    again = CrawlGuard(state_path=path)
    assert again.conditional_headers(url) == {
        "If-None-Match": '"v1"',
        "If-Modified-Since": "Mon, 01 Dec 2026 00:00:00 GMT",
    }
    assert again.cached_body(url) == SITEMAP
    assert "v1" in path.read_text()


def test_answer_without_validators_sends_no_conditional_headers(tmp_path):
    guard = CrawlGuard(state_path=tmp_path / "s.json")
    url = "https://a.com/sitemap.xml"
    guard.remember_http(url, {}, SITEMAP)
    assert guard.conditional_headers(url) == {}


class _Response:
    def __init__(self, status, headers=None, text=""):
        self.status, self.headers, self._text = status, headers or {}, text

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, responses, seen):
        self.responses, self.seen, self.closed = responses, seen, False

    def get(self, url, headers=None):
        self.seen.append(headers or {})
        return self.responses.pop(0)


async def test_304_reuses_the_saved_sitemap(tmp_path):
    guard = CrawlGuard(state_path=tmp_path / "s.json")
    seen: list = []
    responses = [_Response(200, {"ETag": '"v1"'}, SITEMAP), _Response(304)]
    discovery = SitemapDiscovery(guard=guard)
    discovery._session = _Session(responses, seen)
    url = "https://a.com/sitemap.xml"
    assert await discovery._fetch_sitemap(url) == SITEMAP
    assert await discovery._fetch_sitemap(url) == SITEMAP  # 304 answer
    assert seen[0] == {}
    assert seen[1] == {"If-None-Match": '"v1"'}


async def test_304_without_saved_text_is_a_failed_fetch():
    discovery = SitemapDiscovery(guard=CrawlGuard())
    discovery._session = _Session([_Response(304)], [])
    assert await discovery._fetch_sitemap("https://a.com/sitemap.xml") is None
