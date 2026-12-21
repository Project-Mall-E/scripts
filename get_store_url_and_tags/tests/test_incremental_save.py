"""Products are saved while the scrape runs, not only at the end."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from get_store_url_and_tags.app import _product_saver
from get_store_url_and_tags.config import Settings, load_config
from get_store_url_and_tags.models import Product, StoreLink
from get_store_url_and_tags.scraping import orchestrator as module
from get_store_url_and_tags.storage import FirestoreStorageProvider, SupabaseStorageProvider
from get_store_url_and_tags.utils.crawl_guard import CrawlGuard


def _product(n: int, tags: list[str] | None = None, store: str = "Alpha") -> Product:
    return Product(
        store=store,
        item_name=f"Item {n}",
        item_image_links=[],
        item_link=f"https://{store.lower()}.com/p/{n}",
        price=f"${n}",
        tags=list(tags or []),
        categories=[{"url": f"https://{store.lower()}.com/c/{n}", "tags": list(tags or [])}],
    )


class _Scraper:
    """Gives one product per category URL; `extra` adds more for a URL, `fail_at` raises."""

    def __init__(self, extra=None, fail_at=None, error=RuntimeError):
        self.extra = extra or {}
        self.fail_at = fail_at
        self.error = error

    async def scrape(self, page, url, tags, **kwargs):
        n = int(url.rsplit("/", 1)[-1])
        if n == self.fail_at:
            raise self.error("stopped")
        store = url.split("//")[1].split(".")[0].title()
        return [_product(n, tags, store), *self.extra.get(n, [])]

    def style_group_id(self, product):
        return f"style:{product.item_name}"


class _Pool:
    @asynccontextmanager
    async def page(self, **kwargs):
        yield MagicMock()

    async def close(self):
        pass


class _Save:
    """Records the links of each call; the first `raises` calls raise, `bad` links always fail."""

    def __init__(self, raises: int = 0, bad: tuple[int, ...] = ()):
        self.calls: list[list[Product]] = []
        self.raises = raises
        self.bad = {f"https://alpha.com/p/{n}" for n in bad}

    def __call__(self, products):
        self.calls.append(products)
        if len(self.calls) <= self.raises:
            raise RuntimeError("database down")
        return [p for p in products if p.item_link in self.bad]

    def numbers(self, call: int) -> list[int]:
        return [int(p.item_link.rsplit("/", 1)[-1]) for p in self.calls[call]]


def _links(count: int, store: str = "Alpha") -> list[StoreLink]:
    return [
        StoreLink(name=store, url=f"https://{store.lower()}.com/c/{n}", tags=[f"Tag{n}"])
        for n in range(1, count + 1)
    ]


async def _run(save, count, scraper=None, sequential=True, links=None, **kwargs):
    orchestrator = module.ScrapingOrchestrator(
        settings=Settings(store_start_jitter_seconds=0),
        pool=_Pool(),
        save_products=save,
        **kwargs,
    )
    orchestrator.robots_checker.crawl_delay = AsyncMock(return_value=None)
    orchestrator.guard.mark_category_fetched = MagicMock()
    with patch.object(module, "get_scraper_for_store", return_value=scraper or _Scraper()):
        products = await orchestrator.run(links or _links(count), sequential=sequential)
    return orchestrator, products


def _marked(orchestrator) -> list[str]:
    return [c.args[0] for c in orchestrator.guard.mark_category_fetched.call_args_list]


@pytest.mark.asyncio
async def test_saves_every_ten_urls_and_when_the_store_is_done() -> None:
    save = _Save()
    orchestrator, _ = await _run(save, 25)
    assert [save.numbers(i) for i in range(3)] == [
        list(range(1, 11)),
        list(range(11, 21)),
        list(range(21, 26)),
    ]
    assert len(save.calls) == 3
    assert save.calls[0][0].style_group_id == "style:Item 1"
    assert len(_marked(orchestrator)) == 25


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_a_stopped_run_keeps_the_first_twenty(error) -> None:
    """A crash in the scraper, and the cancellation that Ctrl-C causes."""
    save = _Save()
    scraper = _Scraper(fail_at=26, error=error)
    if error is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            await _run(save, 30, scraper)
    else:
        with pytest.raises(RuntimeError):
            await _run(save, 30, scraper)
    assert [n for i in range(len(save.calls)) for n in save.numbers(i)] == list(range(1, 21))


@pytest.mark.asyncio
async def test_a_product_seen_again_is_saved_again_with_all_its_tags() -> None:
    save = _Save()
    await _run(save, 12, _Scraper(extra={12: [_product(1, ["Sale"])]}))
    assert save.numbers(1) == [1, 11, 12]
    again = save.calls[1][0]
    assert again.tags == ["Tag1", "Sale"]
    assert [c["tags"] for c in again.categories] == [["Tag1"], ["Sale"]]


@pytest.mark.asyncio
async def test_a_failed_save_is_logged_and_tried_again(caplog: pytest.LogCaptureFixture) -> None:
    save = _Save(raises=1)
    orchestrator, products = await _run(save, 15)
    assert "[Alpha] Saving 10 products failed: database down" in caplog.text
    assert save.numbers(1) == list(range(1, 16))
    assert len(save.calls) == 2
    assert len(products) == 15
    assert len(_marked(orchestrator)) == 15


@pytest.mark.asyncio
async def test_products_that_never_save_leave_their_pages_unmarked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    save = _Save(bad=(3,))
    orchestrator, _ = await _run(save, 5)
    assert [save.numbers(i) for i in range(len(save.calls))] == [[1, 2, 3, 4, 5], [3]]
    assert "[Alpha] 1 products are not saved" in caplog.text
    assert _marked(orchestrator) == []


@pytest.mark.asyncio
async def test_the_last_save_has_the_product_page_data() -> None:
    save = _Save()
    before_pages: list[int] = []

    async def enrich(self, page, products):
        before_pages.append(len(save.calls))
        products[1].description = "From the product page"
        products[1].pdp_fetched_at = "2026-12-21T10:00:00+00:00"

    with patch.object(module.PdpEnricher, "enrich", enrich):
        await _run(save, 3, enrich_pdp=True)
    assert before_pages == [1]  # the listings are saved before the product pages
    assert save.calls[0][1].description is None
    assert save.numbers(1) == [2]
    assert save.calls[1][0].description == "From the product page"


@pytest.mark.asyncio
async def test_stores_never_save_at_the_same_time() -> None:
    import threading
    import time

    running = threading.Lock()
    overlaps: list[bool] = []

    def save(products):
        free = running.acquire(blocking=False)
        overlaps.append(not free)
        time.sleep(0.02)
        if free:
            running.release()
        return []

    links = _links(10) + _links(10, "Beta")
    await _run(save, 0, sequential=False, links=links)
    assert overlaps == [False, False]


@pytest.mark.asyncio
async def test_without_a_save_function_pages_are_marked_as_they_load() -> None:
    orchestrator, products = await _run(None, 12)
    assert len(products) == 12
    assert len(_marked(orchestrator)) == 12


def test_the_saver_returns_the_products_that_failed() -> None:
    client = MagicMock()

    def rpc(name, args):
        if name == "upsert_products_from_json" or args["p"]["item_link"].endswith("/2"):
            raise RuntimeError("rejected")
        return MagicMock()

    client.rpc.side_effect = rpc
    provider = SupabaseStorageProvider(url="u", key="k")
    provider._client = client
    products = [_product(1), _product(2), replace(_product(3), item_link=None)]
    with patch("get_store_url_and_tags.app._get_storage_provider", return_value=provider):
        failed = _product_saver()(products)
    assert failed == [products[2], products[1]]


@pytest.mark.parametrize("has_photos", [True, False])
def test_firestore_listing_save_keeps_stored_page_data(has_photos: bool) -> None:
    provider = FirestoreStorageProvider()
    provider._client = MagicMock()
    provider._collection = MagicMock()
    doc = provider._collection.document.return_value
    photos = [{"url": "stored.jpg"}] if has_photos else []
    doc.get.return_value.to_dict.return_value = {"product_images": photos}
    provider.upsert(replace(_product(1), item_image_links=["card.jpg"]))
    update = doc.update.call_args.args[0]
    assert update["price"] == "$1"
    assert not {"description", "pdp_fetched_at", "product_images"} & set(update)
    assert ("item_image_links" in update) is not has_photos

    provider.upsert(replace(_product(1), description="New", pdp_fetched_at="2026-12-21"))
    assert doc.update.call_args.args[0]["description"] == "New"
    assert doc.update.call_args.args[0]["brand"] is None  # a page read replaces every field


@pytest.mark.asyncio
async def test_a_page_is_marked_with_the_time_it_was_read() -> None:
    clock = iter(range(100, 200))
    with patch.object(module.time, "time", side_effect=lambda: next(clock)):
        orchestrator, _ = await _run(_Save(), 3)
    times = [c.args[1] for c in orchestrator.guard.mark_category_fetched.call_args_list]
    assert times == sorted(times)
    assert len(set(times)) == 3


def test_the_guard_keeps_the_given_read_time() -> None:
    guard = CrawlGuard()
    guard.mark_category_fetched("https://alpha.com/c/1", 1000.0)
    assert not guard.should_skip_unchanged("Alpha", "https://alpha.com/c/1", "1970-01-01T00:16:41Z")
    assert guard._state["category_fetched_at"][guard._key("https://alpha.com/c/1")] == 1000.0


def test_missing_credentials_stop_the_run_before_scraping(monkeypatch) -> None:
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    with pytest.raises(ValueError, match="SUPABASE_URL"):
        _product_saver()


def test_the_interval_comes_from_the_config(tmp_path: Path) -> None:
    assert load_config().settings.save_every_category_urls == 10
    path = tmp_path / "stores.json"
    path.write_text('{"stores": [], "settings": {"save_every_category_urls": 3}}')
    assert load_config(str(path)).settings.save_every_category_urls == 3
    path.write_text('{"stores": [], "settings": {"save_every_category_urls": 0}}')
    with pytest.raises(ValueError, match="save_every_category_urls"):
        load_config(str(path))
