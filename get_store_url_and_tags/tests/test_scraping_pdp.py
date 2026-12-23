"""Product page stage: JSON-LD parser, applying facts, the enricher and the due check."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from get_store_url_and_tags.app import pdp_due
from get_store_url_and_tags.models import Product
from get_store_url_and_tags.scraping.orchestrator import ScrapingOrchestrator
from get_store_url_and_tags.scraping.pdp import PdpEnricher, apply_pdp, parse_jsonld_product
from get_store_url_and_tags.summary import ScrapeStats
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard


def page(*blocks, title="Shirt"):
    scripts = "".join(
        f'<script type="application/ld+json">{b if isinstance(b, str) else json.dumps(b)}</script>'
        for b in blocks
    )
    return f"<html><head><title>{title}</title>{scripts}</head><body></body></html>"


FULL = {
    "@context": "https://schema.org",
    "@type": "Product",
    "name": "Linen Shirt",
    "description": "  A soft   green shirt. ",
    "sku": "SKU-1",
    "brand": {"@type": "Brand", "name": "Acme"},
    "color": "Sage Green",
    "material": "Linen",
    "image": [
        "https://cdn.example.com/a.jpg",
        {"@type": "ImageObject", "url": "/b.jpg", "width": {"value": "1200"}},
        "https://cdn.example.com/a.jpg",
    ],
    "offers": {
        "@type": "Offer",
        "price": "39.50",
        "priceCurrency": "USD",
        "availability": "https://schema.org/InStock",
        "priceSpecification": [
            {
                "@type": "UnitPriceSpecification",
                "priceType": "https://schema.org/ListPrice",
                "price": 59.5,
            }
        ],
    },
}


def test_parses_every_field():
    facts = parse_jsonld_product(page(FULL), "https://shop.example.com/p/1")
    assert facts["name"] == "Linen Shirt"
    assert facts["description"] == "A soft green shirt."
    assert facts["sku"] == "SKU-1"
    assert facts["brand"] == "Acme"
    assert facts["color_name"] == "Sage Green"
    assert facts["material"] == "Linen"
    assert facts["sale_price"] == Decimal("39.50")
    assert facts["list_price"] == Decimal("59.5")
    assert facts["currency"] == "USD"
    assert facts["in_stock"] is True
    assert facts["images"] == [
        {"url": "https://cdn.example.com/a.jpg", "view": None, "width": None, "position": 1},
        {"url": "https://shop.example.com/b.jpg", "view": None, "width": 1200, "position": 2},
    ]


def test_finds_product_inside_graph_and_list():
    graph = {"@context": "https://schema.org", "@graph": [{"@type": "WebSite"}, FULL]}
    assert parse_jsonld_product(page(graph))["sku"] == "SKU-1"
    assert parse_jsonld_product(page([{"@type": "BreadcrumbList"}, FULL]))["sku"] == "SKU-1"


def test_type_may_be_a_list_and_bad_blocks_are_skipped():
    typed = dict(FULL, **{"@type": ["Product", "Thing"]})
    facts = parse_jsonld_product(page("{not json", typed))
    assert facts["name"] == "Linen Shirt"


def test_missing_fields_are_none_and_not_invented():
    facts = parse_jsonld_product(page({"@type": "Product", "name": "Plain"}))
    assert facts["name"] == "Plain"
    for key in (
        "description",
        "sku",
        "brand",
        "color_name",
        "material",
        "sale_price",
        "list_price",
        "currency",
        "in_stock",
    ):
        assert facts[key] is None, key
    assert facts["images"] == []


def test_no_product_gives_empty_dict():
    assert parse_jsonld_product(page({"@type": "Organization"})) == {}
    assert parse_jsonld_product("<html></html>") == {}
    assert parse_jsonld_product("") == {}


def test_each_value_is_distinct_per_field():
    product = {
        "@type": "Product",
        "name": "N",
        "description": "D",
        "sku": "S",
        "brand": "B",
        "color": "C",
        "material": "M",
        "offers": {"price": "7", "priceCurrency": "EUR"},
    }
    facts = parse_jsonld_product(page(product))
    assert (
        facts["description"],
        facts["sku"],
        facts["brand"],
        facts["color_name"],
        facts["material"],
        facts["sale_price"],
        facts["currency"],
    ) == ("D", "S", "B", "C", "M", Decimal("7"), "EUR")


def test_brand_and_color_lists_and_string_forms():
    facts = parse_jsonld_product(
        page(
            {
                "@type": "Product",
                "brand": "Plain Brand",
                "color": ["Red", "Blue", "Red"],
                "material": [{"name": "Cotton"}, "Wool"],
            }
        )
    )
    assert facts["brand"] == "Plain Brand"
    assert facts["color_name"] == "Red, Blue"
    assert facts["material"] == "Cotton, Wool"


@pytest.mark.parametrize(
    "availability, expected",
    [
        ("https://schema.org/InStock", True),
        ("http://schema.org/LimitedAvailability", True),
        ("https://schema.org/OutOfStock", False),
        ("SoldOut", False),
        ("https://schema.org/PreOrder", None),
        (None, None),
    ],
)
def test_availability(availability, expected):
    offer = {"price": "5"}
    if availability:
        offer["availability"] = availability
    facts = parse_jsonld_product(page({"@type": "Product", "offers": offer}))
    assert facts["in_stock"] is expected


def test_offer_list_uses_lowest_price_and_high_price_as_list_price():
    offers = {
        "@type": "AggregateOffer",
        "lowPrice": "20",
        "highPrice": "30",
        "priceCurrency": "GBP",
    }
    facts = parse_jsonld_product(page({"@type": "Product", "offers": offers}))
    assert facts["sale_price"] == Decimal("20")
    assert facts["list_price"] == Decimal("30")
    two = [{"price": "25", "priceCurrency": "USD"}, {"price": "18", "priceCurrency": "USD"}]
    facts = parse_jsonld_product(page({"@type": "Product", "offers": two}))
    assert facts["sale_price"] == Decimal("18")
    assert facts["list_price"] is None


def test_list_price_not_above_sale_price_is_dropped():
    offer = {"price": "30", "priceSpecification": {"priceType": "ListPrice", "price": "30"}}
    assert parse_jsonld_product(page({"@type": "Product", "offers": offer}))["list_price"] is None


def make_product(link="https://shop.example.com/p/1"):
    return Product(
        store="S",
        item_name="Shirt",
        item_image_links=["https://cdn.example.com/listing.jpg"],
        item_link=link,
        price="$40",
        tags=["Tops"],
        currency=None,
    )


def test_apply_pdp_fills_the_product_and_images():
    product = make_product()
    when = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    apply_pdp(product, parse_jsonld_product(page(FULL), "https://shop.example.com/p/1"), when)
    assert product.description == "A soft green shirt."
    assert product.color_name == "Sage Green"
    assert product.list_price == Decimal("59.5") and product.sale_price == Decimal("39.50")
    assert product.in_stock is True
    assert product.pdp_fetched_at == "2026-12-19T10:00:00+00:00"
    assert [i["position"] for i in product.product_images] == [1, 2]
    assert product.item_image_links == [i["url"] for i in product.product_images]
    assert product.currency == "USD"


def test_apply_pdp_without_images_keeps_listing_images():
    product = make_product()
    apply_pdp(product, parse_jsonld_product(page({"@type": "Product", "name": "x"})))
    assert product.item_image_links == ["https://cdn.example.com/listing.jpg"]
    assert product.product_images == []
    assert product.pdp_fetched_at is not None


class FakePage:
    """Serves HTML per URL; a value that is an Exception is raised, a tuple is (status, html)."""

    def __init__(self, pages):
        self.pages = pages
        self.opened = []
        self._html = ""

    async def goto(self, url, wait_until=None, timeout=None):  # noqa: ASYNC109
        self.opened.append(url)
        value = self.pages[url]
        if isinstance(value, Exception):
            raise value
        status, self._html = value if isinstance(value, tuple) else (200, value)
        return type("R", (), {"status": status})()

    async def content(self):
        return self._html


def fast_guard(**kw):
    kw.setdefault("delay_min", 0)
    kw.setdefault("delay_max", 0)
    kw.setdefault("backoff_seconds", (0.0, 0.0))
    return CrawlGuard(**kw)


async def test_failed_pages_do_not_stop_the_run_and_are_not_stamped():
    urls = [f"https://shop.example.com/p/{i}" for i in range(4)]
    fake = FakePage(
        {
            urls[0]: page(FULL),
            urls[1]: TimeoutError("timeout"),
            urls[2]: page({"@type": "Organization"}),
            urls[3]: page({"@type": "Product", "name": "Last", "sku": "L"}),
        }
    )
    products = [make_product(u) for u in urls]
    enricher = PdpEnricher("S", fast_guard(), page_wait_seconds=0)
    stats = await enricher.enrich(fake, products)
    assert (stats.fetched, stats.failed) == (2, 2)
    assert fake.opened == urls  # the run went on after each failure
    stamped = [p.pdp_fetched_at is not None for p in products]
    assert stamped == [True, False, False, True]
    assert products[3].sku == "L"


async def test_block_backs_off_then_retries_the_same_page():
    url = "https://shop.example.com/p/1"

    class Flaky(FakePage):
        async def goto(self, u, wait_until=None, timeout=None):  # noqa: ASYNC109
            self.opened.append(u)
            blocked = len(self.opened) == 1
            self._html = page(title="Just a moment") if blocked else page(FULL)
            return type("R", (), {"status": 429 if blocked else 200})()

    fake = Flaky({})
    guard = fast_guard()
    product = make_product(url)
    stats = await PdpEnricher("S", guard, page_wait_seconds=0).enrich(fake, [product])
    assert stats.fetched == 1 and fake.opened == [url, url]
    assert guard.counts["S"].blocks == 1


async def test_repeated_block_stops_the_store_and_leaves_rest_unread():
    urls = [f"https://shop.example.com/p/{i}" for i in range(3)]
    fake = FakePage({u: (403, page(title="Access Denied")) for u in urls})
    products = [make_product(u) for u in urls]
    guard = fast_guard(backoff_seconds=(0.0,))
    stats = await PdpEnricher("S", guard, page_wait_seconds=0).enrich(fake, products)
    assert stats.fetched == 0
    assert guard.is_stopped("S")
    assert all(p.pdp_fetched_at is None for p in products)
    assert len(fake.opened) == 2  # first try and one retry, then the store is stopped


async def test_recently_read_page_is_skipped_by_the_guard():
    url = "https://shop.example.com/p/1"
    guard = fast_guard()
    guard.mark_fetched(url)
    fake = FakePage({url: page(FULL)})
    stats = await PdpEnricher("S", guard, page_wait_seconds=0).enrich(fake, [make_product(url)])
    assert fake.opened == [] and stats.skipped == 1


def test_pdp_due_new_old_and_fresh():
    now = datetime(2026, 12, 19, tzinfo=UTC)
    assert pdp_due(None, 30, now)
    assert pdp_due("not a date", 30, now)
    assert pdp_due((now - timedelta(days=31)).isoformat(), 30, now)
    assert not pdp_due((now - timedelta(days=29)).isoformat(), 30, now)
    assert not pdp_due((now - timedelta(days=1)).isoformat().replace("+00:00", "Z"), 30, now)
    assert pdp_due("2026-01-01T00:00:00", 30, now)  # no zone: read as UTC


async def test_orchestrator_stage_reads_only_due_products():
    due = make_product("https://shop.example.com/p/due")
    fresh = make_product("https://shop.example.com/p/fresh")
    fake = FakePage({due.item_link: page(FULL)})
    orch = ScrapingOrchestrator(
        enrich_pdp=True, pdp_select=lambda ps: [p for p in ps if p is due], guard=fast_guard()
    )
    stats = ScrapeStats()
    await orch._enrich_store(fake, "S", [due, fresh], stats, 5)
    assert fake.opened == [due.item_link]
    assert stats.pdp_fetched == 1 and stats.pdp_failed == 0
    assert due.pdp_fetched_at is not None and fresh.pdp_fetched_at is None


def test_stage_is_off_by_default():
    assert ScrapingOrchestrator(guard=fast_guard()).enrich_pdp is False


def test_product_payload_carries_page_facts_as_json():
    from get_store_url_and_tags.storage.common import item_to_dict

    product = make_product()
    apply_pdp(product, parse_jsonld_product(page(FULL), product.item_link))
    data = json.loads(json.dumps(item_to_dict(product)))
    assert data["list_price"] == 59.5 and data["sale_price"] == 39.5
    assert data["in_stock"] is True and data["color_name"] == "Sage Green"
    assert data["product_images"][0]["position"] == 1
    plain = item_to_dict(make_product())
    assert plain["pdp_fetched_at"] is None and plain["product_images"] == []


def test_saved_american_eagle_product_page():
    from pathlib import Path

    html = (Path(__file__).parent / "fixtures/americaneagle/product-page-jsonld.html").read_text()
    facts = parse_jsonld_product(
        html, "https://www.ae.com/us/en/p/men/tops/t-shirts/x/2171_5524_100"
    )
    assert facts["sku"] == "2171_5524_100"
    assert facts["brand"] == "AE"
    assert facts["color_name"] == "White"
    assert facts["material"] == "100% Cotton"
    assert facts["sale_price"] == Decimal("30") and facts["currency"] == "USD"
    assert facts["in_stock"] is True
    assert facts["description"].startswith("Varsity-inspired style")
    assert facts["images"][0]["url"] == "https://s7d2.scene7.com/is/image/aeo/2171_5524_100_of"
