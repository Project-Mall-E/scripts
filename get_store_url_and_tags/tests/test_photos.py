import asyncio
import base64
import urllib.error

from get_store_url_and_tags.enrichment.photos import PhotoFetcher
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard


def _opener(calls, data=b"photo"):
    def opener(req, timeout):
        calls.append(req)
        return data

    return opener


def test_sends_identity_and_waits_for_host(tmp_path):
    calls, waits = [], []
    f = PhotoFetcher(tmp_path, "BotAgent/1.0", waits.append, opener=_opener(calls))
    out = f("https://img.shop-a.com/1.jpg")
    assert base64.b64decode(out) == b"photo"
    assert waits == ["img.shop-a.com"]
    assert calls[0].get_header("User-agent") == "BotAgent/1.0"


def test_two_products_on_one_host_wait_for_image_delay(tmp_path):
    guard = CrawlGuard(image_delay_min=0.2, image_delay_max=0.2)
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    loop = asyncio.new_event_loop()

    def wait(host):
        loop.run_until_complete(guard.before_image(host))

    import unittest.mock as m

    with m.patch("get_store_url_and_tags.utils.crawl_guard.asyncio.sleep", fake_sleep):
        f = PhotoFetcher(tmp_path, "UA", wait, opener=_opener([]))
        f("https://img.shop-a.com/1.jpg")
        f("https://img.shop-a.com/2.jpg")
        f("https://img.shop-b.com/3.jpg")
    loop.close()
    assert len(slept) == 1 and 0 < slept[0] <= 0.2  # second photo on host A waited; B did not


def test_cached_photo_makes_no_request(tmp_path):
    calls, waits = [], []
    f = PhotoFetcher(tmp_path, "UA", waits.append, opener=_opener(calls, b"first"))
    f("https://h.com/a.jpg")
    again = PhotoFetcher(tmp_path, "UA", waits.append, opener=_opener(calls, b"other"))
    out = again("https://h.com/a.jpg")
    assert base64.b64decode(out) == b"first"
    assert len(calls) == 1 and waits == ["h.com"] and again.cache_hits == 1


def test_different_urls_do_not_share_a_cache_entry(tmp_path):
    f = PhotoFetcher(tmp_path, "UA", opener=lambda r, t: r.full_url.encode())
    assert base64.b64decode(f("https://h.com/a.jpg")) == b"https://h.com/a.jpg"
    assert base64.b64decode(f("https://h.com/b.jpg")) == b"https://h.com/b.jpg"


def _http_error(code):
    def opener(req, timeout):
        raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)

    return opener


def test_403_and_429_stop_the_host_only(tmp_path):
    for code in (403, 429):
        d = tmp_path / str(code)
        calls = []
        f = PhotoFetcher(d, "UA", opener=_http_error(code))
        assert f("https://blocked.com/1.jpg") is None
        # second photo on the same host: no request is made
        f.wait = calls.append
        assert f("https://blocked.com/2.jpg") is None
        assert calls == []
        assert f.stopped_hosts() == {"blocked.com"}
        # another host still downloads
        f._opener = _opener(calls)
        assert f("https://ok.com/1.jpg") is not None
        assert calls == ["ok.com"] or len(calls) >= 1


def test_other_errors_do_not_stop_the_host(tmp_path):
    f = PhotoFetcher(tmp_path, "UA", opener=_http_error(404))
    assert f("https://h.com/1.jpg") is None
    assert f.stopped_hosts() == set()


def test_cached_photo_of_stopped_host_is_still_used(tmp_path):
    ok = PhotoFetcher(tmp_path, "UA", opener=_opener([], b"x"))
    ok("https://h.com/1.jpg")
    f = PhotoFetcher(tmp_path, "UA", opener=_http_error(429))
    assert f("https://h.com/2.jpg") is None
    assert f("https://h.com/1.jpg") is not None
