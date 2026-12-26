"""Tests for check_store.py: the report, field shares and the fixture saving."""

from decimal import Decimal
from pathlib import Path

import pytest

from get_store_url_and_tags import check_store as cs
from get_store_url_and_tags.app import PipelineResult
from get_store_url_and_tags.config import Config, Settings
from get_store_url_and_tags.models import Product, StoreDefinition, StoreLink
from get_store_url_and_tags.orchestrator import DiscoveryOrchestrator
from get_store_url_and_tags.summary import StoreSummary


def _product(i: int, **kw) -> Product:
    base = dict(
        store="Fake",
        item_name=f"Shirt {i}",
        item_image_links=[f"https://fake.test/i{i}.jpg"],
        item_link=f"https://fake.test/p/{i}",
        price=f"${10 + i}.00",
        tags=["Womens", "Tops"],
        item_descriptions=["red"],
        price_amount=Decimal(10 + i),
    )
    base.update(kw)
    return Product(**base)


def _config() -> Config:
    store = StoreDefinition(
        name="Fake Store",
        homepage="https://fake.test",
        domain="fake.test",
        discovery_strategy="auto",
        extra_category_patterns=[],
        extra_exclude_patterns=[],
        max_path_depth=None,
    )
    return Config(stores=[store], settings=Settings())


def _summary(status: str = "ok", products: int = 4) -> StoreSummary:
    return StoreSummary("Fake Store", "sitemap", 8, 1, products, 2, status)


def _links(n: int) -> list[StoreLink]:
    return [
        StoreLink(name="Fake Store", url=f"https://fake.test/c/{i}", tags=["Womens", f"Cat{i}"])
        for i in range(n)
    ]


def test_missing_field_shares_counts_each_field_separately() -> None:
    products = [
        _product(1, price=None),
        _product(2, item_image_links=[]),
        _product(3, item_image_links=[]),
        _product(4),
    ]
    shares = cs.missing_field_shares(products)
    assert shares["price"] == 0.25
    assert shares["images"] == 0.5
    assert shares["name"] == 0.0


def test_missing_field_shares_empty_without_products() -> None:
    assert cs.missing_field_shares([]) == {}


def test_resolve_store_name_ignores_case_and_rejects_unknown() -> None:
    assert cs.resolve_store_name(_config(), "fake store") == "Fake Store"
    with pytest.raises(ValueError, match="Unknown store 'nope'.*Fake Store"):
        cs.resolve_store_name(_config(), "nope")


def test_format_check_prints_five_urls_three_products_and_shares() -> None:
    pipeline = PipelineResult(
        entries=_links(8),
        products=[_product(i) for i in range(4)],
        summaries=[_summary()],
    )
    out = cs.format_check(cs.result_from_pipeline("Fake Store", pipeline))
    assert "Strategy:  sitemap" in out
    assert "URLs:      8" in out
    assert out.count("https://fake.test/c/") == 6  # 5 samples + the scraped line
    assert "https://fake.test/c/4" in out
    assert "https://fake.test/c/5" not in out.replace("Scraped:   https://fake.test/c/0", "")
    assert "Products:  4" in out
    assert "Womens / Cat0" in out
    assert "price" in out and "0%" in out
    assert "Shirt 2" in out and "Shirt 3" not in out  # 3 sample products
    assert "Dropped:   2" in out


def test_format_check_without_products_has_no_field_table() -> None:
    pipeline = PipelineResult(entries=[], products=None, summaries=[_summary("no-urls", 0)])
    result = cs.result_from_pipeline("Fake Store", pipeline)
    out = cs.format_check(result)
    assert "Scraped:   (no page scraped)" in out
    assert "Missing fields" not in out
    assert not result.ok


async def test_check_store_scrapes_one_page_and_saves_a_cleaned_fixture(
    monkeypatch, tmp_path: Path
) -> None:
    seen = {}

    async def fake_run(config, options):
        seen["stores"] = options.stores_filter
        seen["max"] = options.max_urls_per_shop
        options.html_sink(
            "https://fake.test/c/women/tops/cat1",
            "<html><script src='t.js'></script><p>Shirt</p></html>",
        )
        return PipelineResult(
            entries=_links(2), products=[_product(1)], summaries=[_summary(products=1)]
        )

    monkeypatch.setattr(cs, "run_pipeline", fake_run)
    result = await cs.check_store(_config(), "fake store", save_fixture=True, fixtures_dir=tmp_path)
    assert seen == {"stores": ["Fake Store"], "max": 1}
    assert result.ok
    assert result.scraped_url == "https://fake.test/c/women/tops/cat1"
    saved = tmp_path / "fakestore" / "tops-cat1.html"
    assert result.fixture_path == saved
    assert "<p>Shirt</p>" in saved.read_text()
    assert "t.js" not in saved.read_text()


async def test_check_store_does_not_save_a_fixture_unless_asked(monkeypatch, tmp_path) -> None:
    async def fake_run(config, options):
        options.html_sink("https://fake.test/c/1", "<p>x</p>")
        return PipelineResult(entries=_links(1), products=[_product(1)], summaries=[_summary()])

    monkeypatch.setattr(cs, "run_pipeline", fake_run)
    result = await cs.check_store(_config(), "Fake Store", fixtures_dir=tmp_path)
    assert result.fixture_path is None
    assert list(tmp_path.iterdir()) == []


async def test_check_store_reports_when_no_page_was_scraped(monkeypatch, tmp_path) -> None:
    async def fake_run(config, options):
        return PipelineResult(entries=[], products=None, summaries=[_summary("no-urls", 0)])

    monkeypatch.setattr(cs, "run_pipeline", fake_run)
    result = await cs.check_store(_config(), "Fake Store", save_fixture=True, fixtures_dir=tmp_path)
    assert result.fixture_path is None
    assert result.fixture_error == "no page was scraped"


async def test_check_store_turns_off_only_the_start_wait(monkeypatch, tmp_path, capsys) -> None:
    config = _config()
    config.settings.store_start_jitter_seconds = 50.0
    seen = {}

    async def fake_run(run_config, options):
        seen["settings"] = run_config.settings
        seen["sequential"] = options.sequential
        options.progress("Starting discovery")
        return PipelineResult(summaries=[_summary("no-urls", 0)])

    monkeypatch.setattr(cs, "run_pipeline", fake_run)
    await cs.check_store(config, "fake store", fixtures_dir=tmp_path)
    assert seen["settings"] == Settings(store_start_jitter_seconds=0.0)
    assert seen["sequential"] is False
    assert config.settings.store_start_jitter_seconds == 50.0  # the caller's config is kept
    out = capsys.readouterr()
    assert out.err == "check-store: Starting discovery for Fake Store\n"
    assert out.out == ""


async def test_check_store_never_sleeps_the_start_wait(monkeypatch, tmp_path, capsys) -> None:
    """Through the real pipeline and discovery orchestrator: no start wait, one progress line."""
    config = _config()
    config.settings.store_start_jitter_seconds = 50.0
    waits: list[float] = []

    async def fake_sleep(self, seconds: float) -> None:
        waits.append(seconds)

    async def no_urls(self, store):
        return []

    async def allowed(self, store, urls):
        return False

    init = DiscoveryOrchestrator.__init__

    def init_with_fake_sleep(self, *args, **kwargs):
        init(self, *args, **kwargs)
        self._sleep = fake_sleep.__get__(self)

    monkeypatch.setattr(DiscoveryOrchestrator, "__init__", init_with_fake_sleep)
    monkeypatch.setattr(DiscoveryOrchestrator, "_discover_fresh", no_urls)
    monkeypatch.setattr(DiscoveryOrchestrator, "_refused", allowed)
    result = await cs.check_store(config, "Fake Store", debug_dir=tmp_path)
    assert waits == []
    assert result.urls == []
    assert "Starting discovery for Fake Store" in capsys.readouterr().err
