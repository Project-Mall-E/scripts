"""Only https links on the store's own hosts are saved."""

import asyncio
from unittest.mock import MagicMock

import pytest

from get_store_url_and_tags.models import Product, StoreLink
from get_store_url_and_tags.scraping import orchestrator as module
from get_store_url_and_tags.scraping.link_check import LinkCheck
from get_store_url_and_tags.summary import build_summaries, format_summary
from get_store_url_and_tags.utils.urls import abs_url, is_https_url

from .test_incremental_save import _Pool


def _product(link: str | None, photos: list[str] | None = None) -> Product:
    return Product(
        store="AmericanEagle",
        item_name=f"Item {link}",
        item_image_links=list(photos or []),
        item_link=link,
        price="$5",
        tags=[],
        product_images=[{"url": u, "view": "f"} for u in photos or []],
    )


@pytest.mark.parametrize(
    "link",
    ["https://www.ae.com/p/1", "https://ae.com/p/1", "HTTPS://WWW.AE.COM/p/1"],
)
def test_the_stores_own_https_link_is_kept(link: str) -> None:
    assert LinkCheck("AmericanEagle", ["ae.com"]).apply([_product(link)])


@pytest.mark.parametrize(
    "link",
    [
        "http://www.ae.com/p/1",
        "file:///etc/passwd",
        "intent://www.ae.com/#Intent;scheme=https;end",
        "javascript:alert(1)",
        "https://www.example.org/p/1",
        "https://www.ae.com.example.org/p/1",
        "https://notae.com/p/1",
        "https://www.ae.com@example.org/p/1",
        "https://example.org\\@www.ae.com/p/1",
        "https://example.org\\.ae.com/p/1",
        "https://example.org%2F.ae.com/p/1",
        "https://www.ae.com:port/p/1",
        "/p/1",
    ],
)
def test_other_links_are_refused(link: str) -> None:
    check = LinkCheck("AmericanEagle", ["ae.com"])
    assert check.apply([_product(link)]) == []
    assert check.refused_products == {link}


def test_photos_need_https_but_not_the_store_host() -> None:
    check = LinkCheck("AmericanEagle", ["ae.com"])
    good = "https://s7d2.scene7.com/is/image/aeo/1"
    bad = ["http://s7d2.scene7.com/2", "file:///etc/passwd"]
    product = _product("https://www.ae.com/p/1", [good, *bad])
    [kept] = check.apply([product])
    assert kept.item_image_links == [good]
    assert [i["url"] for i in kept.product_images] == [good]
    check.apply([product])
    assert check.refused_photos == set(bad)


def test_a_product_without_a_link_is_left_for_storage_to_report() -> None:
    assert LinkCheck("AmericanEagle", ["ae.com"]).apply([_product(None)])


@pytest.mark.parametrize(
    ("href", "base", "expected"),
    [
        ("intent://x", "https://www.ae.com/", None),
        ("file:///etc/passwd", "https://www.ae.com/", None),
        ("ftp://ae.com/a", "https://www.ae.com/", None),
        ("http://ae.com/a", "https://www.ae.com/", "http://ae.com/a"),
        ("//cdn.example.com/a.jpg", "", "https://cdn.example.com/a.jpg"),
    ],
)
def test_abs_url_accepts_only_web_links(href: str, base: str, expected: str | None) -> None:
    assert abs_url(href, base) == expected


def test_is_https_url_refuses_non_text() -> None:
    assert not is_https_url(None)
    assert not is_https_url(3)


class _Scraper:
    cards_dropped = 0

    async def scrape(self, page, url, tags, **kwargs):
        return [
            _product("https://www.ae.com/p/1", ["http://img.example.com/1.jpg"]),
            _product("https://www.example.org/p/2"),
            _product("http://www.ae.com/p/3"),
        ]

    def style_group_id(self, product):
        return None


@pytest.mark.parametrize("domains", [{"AmericanEagle": ("ae.com",)}, {}])
def test_scrape_saves_only_accepted_links_and_counts_the_rest(monkeypatch, domains) -> None:
    monkeypatch.setattr(module, "get_scraper_for_store", lambda name: _Scraper())
    saved: list[Product] = []
    orchestrator = module.ScrapingOrchestrator(
        pool=_Pool(),
        guard=MagicMock(
            **{
                "is_stopped.return_value": None,
                "apply_rest.return_value": None,
                "should_skip_unchanged.return_value": False,
                "counts": {},
                "category_last_read.return_value": 0,
            }
        ),
        robots_checker=MagicMock(crawl_delay=_no_delay),
        save_products=lambda batch: saved.extend(batch) or [],
        store_domains=domains,
    )
    entry = StoreLink(name="AmericanEagle", url="https://www.ae.com/c/1", tags=[])
    returned = asyncio.run(orchestrator.run([entry], sequential=True))

    # A store whose domains are not listed saves nothing.
    expected = ["https://www.ae.com/p/1"] if domains else []
    assert [p.item_link for p in saved] == expected
    assert [p.item_link for p in returned] == expected
    stats = orchestrator.store_stats["AmericanEagle"]
    assert (stats.refused_products, stats.refused_photos) == ((2, 1) if domains else (3, 0))
    [row] = build_summaries(
        ["AmericanEagle"], {}, [entry], orchestrator.store_stats, ["AmericanEagle"]
    )
    assert (row.refused_products, row.refused_photos) == (
        stats.refused_products,
        stats.refused_photos,
    )
    assert "Refused products" in format_summary([row])


async def _no_delay(url: str) -> None:
    return None
