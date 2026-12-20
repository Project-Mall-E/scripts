"""Scene7 gallery stage: answer parsing, URL building, view order, failures, skipping."""

import json

import pytest

from get_store_url_and_tags.config import load_config
from get_store_url_and_tags.models import Product
from get_store_url_and_tags.scraping.scene7 import (
    GalleryConfig,
    Scene7Gallery,
    exists_url,
    image_url,
    parse_exists,
    sku_from_link,
)
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard

CFG = GalleryConfig(
    host="img.example.com", company="shop", views=("of", "os", "ob", "f"), width=1200
)
LINK = "https://www.ae.com/us/en/p/men/tops/shirt/2171_5524_100"


def answer(value):
    return f'/*jsonp*/s7jsonResponse({{"catalogRecord.exists":"{value}"}},"");'


def product(link=LINK):
    return Product(
        store="AmericanEagle",
        item_name="Shirt",
        item_image_links=["https://img.example.com/is/image/shop/2171_5524_100_of?wid=300"],
        item_link=link,
        price=None,
        tags=[],
    )


def guard(**kw):
    return CrawlGuard(image_delay_min=0, image_delay_max=0, backoff_seconds=(0.0,), **kw)


def fetcher(exists, calls=None, status=200):
    """exists: dict view -> '1' / '0' / raw text. Missing view answers 0."""

    async def fetch(url):
        view = url.split("?")[0].rsplit("_", 1)[-1]
        if calls is not None:
            calls.append(url)
        value = exists.get(view, "0")
        return status, value if value.startswith("/*") else answer(value)

    return fetch


@pytest.mark.parametrize(
    "text,expected",
    [
        (answer(1), True),
        (answer(0), False),
        ('{"catalogRecord.exists":"1"}', True),
        ("/*jsonp*/s7jsonResponse({not json},\"\");", None),
        ("", None),
        (None, None),
        ('s7jsonResponse({"other":"1"},"");', None),
        ('s7jsonResponse({"catalogRecord.exists":"2"},"");', None),
    ],
)
def test_parse_exists(text, expected):
    assert parse_exists(text) is expected


def test_urls_for_sku_view_and_size():
    assert exists_url(CFG, "2171_5524_100", "of") == (
        "https://img.example.com/is/image/shop/2171_5524_100_of?req=exists,json"
    )
    assert image_url(CFG, "2171_5524_100", "of") == (
        "https://img.example.com/is/image/shop/2171_5524_100_of?wid=1200"
    )


@pytest.mark.parametrize(
    "link,sku",
    [
        (LINK, "2171_5524_100"),
        (LINK + "/", "2171_5524_100"),
        (LINK + "?color=1#x", "2171_5524_100"),
        (None, None),
        ("https://www.ae.com/us/en/", "en"),  # last segment is taken as is
        ("https://www.ae.com/a/b c", None),
    ],
)
def test_sku_from_link(link, sku):
    assert sku_from_link(link) == sku


def test_config_needs_host_company_views():
    with pytest.raises(ValueError):
        GalleryConfig.from_dict({"host": "h", "company": "c", "views": []})
    cfg = GalleryConfig.from_dict({"host": "h", "company": "c", "views": ["of"]})
    assert cfg.width == 1200 and cfg.refresh_days == 7.0


async def test_saves_only_existing_views_in_config_order():
    p = product()
    gallery = Scene7Gallery("AE", CFG, guard(), fetch=fetcher({"f": "1", "of": "1", "ob": "1"}))
    stats = await gallery.run([p])
    assert [i["view"] for i in p.product_images] == ["of", "ob", "f"]
    assert [i["position"] for i in p.product_images] == [1, 2, 3]
    assert all(i["width"] == 1200 for i in p.product_images)
    assert p.product_images[1]["url"].endswith("2171_5524_100_ob?wid=1200")
    assert p.item_image_links == [i["url"] for i in p.product_images]
    assert (stats.checked, stats.images, stats.failed) == (1, 3, 0)


async def test_every_view_is_checked_once_with_exists_request():
    calls = []
    await Scene7Gallery("AE", CFG, guard(), fetch=fetcher({"of": "1"}, calls)).run([product()])
    assert len(calls) == 4 and all(c.endswith("?req=exists,json") for c in calls)


async def test_no_view_keeps_listing_images():
    p = product()
    before = list(p.item_image_links)
    stats = await Scene7Gallery("AE", CFG, guard(), fetch=fetcher({})).run([p])
    assert p.product_images == [] and p.item_image_links == before
    assert (stats.checked, stats.empty, stats.images) == (1, 1, 0)


async def test_bad_answer_leaves_product_alone_and_retries_next_run():
    p = product()
    g = guard()
    bad = {"of": "1", "os": '/*jsonp*/s7jsonResponse({oops},"");'}
    stats = await Scene7Gallery("AE", CFG, g, fetch=fetcher(bad)).run([p])
    assert p.product_images == [] and stats.failed == 1 and stats.checked == 0
    stats = await Scene7Gallery("AE", CFG, g, fetch=fetcher({"of": "1"})).run([p])
    assert stats.checked == 1  # not marked as checked after the failure


async def test_network_error_is_isolated_to_the_product():
    first, second = product(LINK), product(LINK.replace("100", "200"))

    async def fetch(url):
        if "_100_" in url:
            raise OSError("boom")
        return 200, answer("1")

    stats = await Scene7Gallery("AE", CFG, guard(), fetch=fetch).run([first, second])
    assert first.product_images == [] and len(second.product_images) == 4
    assert (stats.failed, stats.checked) == (1, 1)


async def test_recent_check_is_skipped_until_refresh_days_pass(tmp_path):
    g = guard(state_path=tmp_path / "state.json")
    calls = []
    await Scene7Gallery("AE", CFG, g, fetch=fetcher({"of": "1"}, calls)).run([product()])
    n = len(calls)
    stats = await Scene7Gallery("AE", CFG, g, fetch=fetcher({"of": "1"}, calls)).run([product()])
    assert len(calls) == n and stats.skipped == 1
    short = GalleryConfig.from_dict({**CFG.__dict__, "views": list(CFG.views), "refresh_days": 0})
    stats = await Scene7Gallery("AE", short, g, fetch=fetcher({"of": "1"}, calls)).run([product()])
    assert len(calls) > n and stats.skipped == 0


async def test_product_without_sku_is_skipped():
    calls = []
    stats = await Scene7Gallery("AE", CFG, guard(), fetch=fetcher({}, calls)).run(
        [product(None)]
    )
    assert calls == [] and stats.skipped == 1


async def test_block_backs_off_then_stops_the_store():
    g = guard()
    calls = []
    stats = await Scene7Gallery("AE", CFG, g, fetch=fetcher({}, calls, status=429)).run(
        [product(), product(LINK.replace("100", "200"))]
    )
    assert g.is_stopped("AE") and len(calls) == 2  # first try + one retry, then stop
    assert stats.checked == 0


async def test_image_pacing_uses_image_delay():
    g = guard()
    paced = []

    async def before_image(host):
        paced.append(host)

    g.before_image = before_image
    await Scene7Gallery("AE", CFG, g, fetch=fetcher({})).run([product()])
    assert paced == ["img.example.com"] * 4


def test_ae_config_lists_views_in_stores_json():
    store = next(s for s in load_config().stores if s.name == "AmericanEagle")
    cfg = GalleryConfig.from_dict(store.gallery)
    assert cfg.host == "s7d2.scene7.com" and cfg.company == "aeo"
    assert cfg.views[:3] == ("of", "os", "ob") and len(cfg.views) == 11
    assert json.loads(json.dumps(store.gallery)) == store.gallery


async def test_orchestrator_runs_gallery_only_for_configured_stores():
    from get_store_url_and_tags.scraping import orchestrator as orch
    from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator
    from get_store_url_and_tags.summary import ScrapeStats

    seen = []

    async def fake_run(self, products):
        seen.append(self.store_name)
        self.stats.checked = len(products)
        return self.stats

    original = orch.Scene7Gallery.run
    orch.Scene7Gallery.run = fake_run
    try:
        o = ScrapingOrchestrator(galleries={"AE": CFG}, guard=guard())
        stats = ScrapeStats()
        await o._gallery_store("AE", [product()], stats)
    finally:
        orch.Scene7Gallery.run = original
    assert seen == ["AE"] and stats.gallery_checked == 1
    assert ScrapingOrchestrator(guard=guard()).galleries == {}
