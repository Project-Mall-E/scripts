"""Gallery stage for Scene7 image servers: find every view of a product without its page.

Scene7 answers `<host>/is/image/<company>/<sku>_<view>?req=exists,json` with
`s7jsonResponse({"catalogRecord.exists":"1"},"")`. For each product the stage asks about every
configured view, keeps the views that exist, in the configured order, and saves them at one fixed
large width. The view list lives in config/stores.json, so new views need no code change.
"""

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import aiohttp

from ..models import Product
from ..utils.crawl_guard import CrawlGuard, StoreStopped
from ..utils.logger import get_logger

logger = get_logger(__name__)

BLOCK_STATUSES = (403, 429)
_SKU_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_JSON_RE = re.compile(r"\((\{.*\})\s*,")


@dataclass(frozen=True)
class GalleryConfig:
    """The `gallery` block of a store in stores.json."""

    host: str
    company: str
    views: tuple[str, ...]
    width: int = 1200
    refresh_days: float = 7.0
    type: str = "scene7"

    @classmethod
    def from_dict(cls, data: dict) -> "GalleryConfig":
        views = tuple(str(v) for v in data.get("views", []))
        if not data.get("host") or not data.get("company") or not views:
            raise ValueError("gallery needs host, company and a non-empty views list")
        return cls(
            host=str(data["host"]),
            company=str(data["company"]),
            views=views,
            width=int(data.get("width", 1200)),
            refresh_days=float(data.get("refresh_days", 7.0)),
            type=str(data.get("type", "scene7")),
        )


def sku_from_link(link: str | None) -> str | None:
    """The SKU is the last path segment of the product URL (`.../2171_5524_100`)."""
    if not link:
        return None
    segment = urlsplit(link.strip()).path.rstrip("/").rsplit("/", 1)[-1]
    return segment if _SKU_RE.match(segment) else None


def exists_url(config: GalleryConfig, sku: str, view: str) -> str:
    return f"https://{config.host}/is/image/{config.company}/{sku}_{view}?req=exists,json"


def image_url(config: GalleryConfig, sku: str, view: str) -> str:
    return f"https://{config.host}/is/image/{config.company}/{sku}_{view}?wid={config.width}"


def parse_exists(text: str | None) -> bool | None:
    """True or False from an exists answer; None when the text is not a usable answer."""
    match = _JSON_RE.search(text or "")
    raw = match.group(1) if match else (text or "").strip()
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    value = data.get("catalogRecord.exists") if isinstance(data, dict) else None
    if str(value) == "1":
        return True
    if str(value) == "0":
        return False
    return None


Fetch = Callable[[str], Awaitable[tuple[int | None, str]]]


async def _http_fetch(session: aiohttp.ClientSession, url: str) -> tuple[int | None, str]:
    async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as response:
        return response.status, await response.text()


@dataclass
class GalleryStats:
    checked: int = 0  # products whose views were all answered and saved (or found empty)
    images: int = 0  # views saved
    failed: int = 0  # products left for a later run (unanswered view, bad answer)
    skipped: int = 0  # products with no SKU in the link, or checked recently
    empty: int = 0  # products with no view at all (the listing images stay)
    errors: list[str] = field(default_factory=list)


class Scene7Gallery:
    """Finds the views of each product of one store, behind the guard's image-server pacing."""

    def __init__(
        self,
        store_name: str,
        config: GalleryConfig,
        guard: CrawlGuard,
        fetch: Fetch | None = None,
    ):
        self.store_name = store_name
        self.config = config
        self.guard = guard
        self._fetch = fetch
        self.stats = GalleryStats()

    @staticmethod
    def _state_key(config: GalleryConfig, sku: str) -> str:
        return f"scene7:{config.host}/{config.company}/{sku}"

    async def run(self, products: list[Product]) -> GalleryStats:
        session = None
        fetch = self._fetch
        if fetch is None:
            session = aiohttp.ClientSession()

            async def fetch(url: str) -> tuple[int | None, str]:
                return await _http_fetch(session, url)

        try:
            for product in products:
                try:
                    await self._one(product, fetch)
                except StoreStopped as e:
                    logger.warning("[%s] Gallery stopped: %s", self.store_name, e.reason)
                    break
        finally:
            if session is not None:
                await session.close()
        logger.info(
            "[%s] Galleries: %d checked (%d images, %d without views), %d failed, %d skipped",
            self.store_name,
            self.stats.checked,
            self.stats.images,
            self.stats.empty,
            self.stats.failed,
            self.stats.skipped,
        )
        return self.stats

    async def _one(self, product: Product, fetch: Fetch) -> None:
        sku = sku_from_link(product.item_link)
        if sku is None:
            self.stats.skipped += 1
            return
        key = self._state_key(self.config, sku)
        if self.guard.recently_fetched(key, self.config.refresh_days):
            self.stats.skipped += 1
            return
        found: list[str] = []
        for view in self.config.views:
            answer = await self._exists(fetch, exists_url(self.config, sku, view))
            if answer is None:  # unknown: keep the earlier gallery rather than save a partial one
                self.stats.failed += 1
                return
            if answer:
                found.append(view)
        self.guard.mark_fetched(key)
        self.stats.checked += 1
        if not found:
            self.stats.empty += 1
            return
        apply_gallery(product, self.config, sku, found)
        self.stats.images += len(found)

    async def _exists(self, fetch: Fetch, url: str) -> bool | None:
        attempt = 0
        while True:
            await self.guard.before_image(self.config.host)
            try:
                status, text = await fetch(url)
            except (aiohttp.ClientError, TimeoutError, OSError) as e:
                logger.warning("[%s] Image check failed %s: %s", self.store_name, url, e)
                return None
            if status in BLOCK_STATUSES:
                reason = f"image server answered {status}"
                if not await self.guard.backoff(self.store_name, attempt, reason):
                    raise StoreStopped(
                        self.store_name, self.guard.is_stopped(self.store_name) or reason
                    )
                attempt += 1
                continue
            if status != 200:
                return None
            return parse_exists(text)


def apply_gallery(product: Product, config: GalleryConfig, sku: str, views: list[str]) -> None:
    """Replace the product's photos with the found views, in config order."""
    urls = [image_url(config, sku, v) for v in views]
    product.product_images = [
        {"url": url, "view": v, "width": config.width, "position": i}
        for i, (url, v) in enumerate(zip(urls, views, strict=True), start=1)
    ]
    product.item_image_links = urls
