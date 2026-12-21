"""Polite crawling: per-store pacing, bot-check stop, daily page budget, recent-page skip.

The scraper asks the guard before each page load. The guard never hides who is crawling;
it only slows down, skips and stops.
"""

import asyncio
import hashlib
import json
import random
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urldefrag, urlparse

from .logger import get_logger

logger = get_logger(__name__)

BLOCK_STATUSES = frozenset({403, 429})
# Lower-case text in the page title that means a bot check, not a store page.
CHALLENGE_TITLE_MARKERS = (
    "client challenge",
    "just a moment",
    "access denied",
    "attention required",
    "are you a robot",
    "verify you are human",
    "pardon our interruption",
)


class StoreStopped(Exception):
    """The store is stopped for the rest of the run (blocked or out of budget)."""

    def __init__(self, store: str, reason: str):
        super().__init__(f"{store} stopped: {reason}")
        self.store = store
        self.reason = reason


# Lower-case text in a page body that means a bot-check service answered, whatever the title says.
CHALLENGE_BODY_MARKERS = (
    "captcha-delivery.com",
    "datadome",
    "_incapsula_resource",
    "px-captcha",
    "cf-chl-",
)


def block_reason(status: int | None, title: str | None, body: str | None = None) -> str | None:
    """Why a response looks like a block (HTTP 403/429, bot-check title or body), else None."""
    lowered_body = (body or "").lower()
    body_marker = next((m for m in CHALLENGE_BODY_MARKERS if m in lowered_body), None)
    if isinstance(status, int) and status in BLOCK_STATUSES:
        suffix = f", bot check marker {body_marker!r} in page" if body_marker else ""
        return f"HTTP {status}{suffix}"
    if body_marker:
        return f"bot check page (marker {body_marker!r} in page, title {title!r})"
    lowered = (title or "").strip().lower()
    for marker in CHALLENGE_TITLE_MARKERS:
        if marker in lowered:
            return f"bot check page ({title.strip()!r})"
    return None


class BlockedPage(Exception):
    """A page load came back as a block (HTTP 403/429 or a bot-check page)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class CrawlCounts:
    """What the guard saw for one store; printed in the run summary."""

    fetched: int = 0  # scraping page loads
    discovery_fetched: int = 0  # navigation and link crawler page loads (also in the daily budget)
    skipped: int = 0
    blocks: int = 0
    stopped_reason: str | None = None
    blocked: bool = False  # the store was stopped because of a block (not a budget or rest)
    slowed_delay: tuple[float, float] | None = None  # raised delay range after a block


class CrawlGuard:
    """One guard per run. All page loads of a store go through before_page()."""

    def __init__(
        self,
        delay_min: float = 2.0,
        delay_max: float = 5.0,
        default_budget: int | None = 500,
        budgets: dict[str, int] | None = None,
        recent_days: float = 7.0,
        image_delay_min: float = 0.5,
        image_delay_max: float = 1.5,
        backoff_seconds: tuple[float, ...] = (30.0, 120.0),
        max_blocks_per_run: int | None = 3,
        block_delay_factor: float = 4.0,
        max_block_delay_seconds: float = 300.0,
        block_rest_hours: float = 24.0,
        max_block_rest_days: float = 7.0,
        ignore_block_rest: bool = False,
        state_path: Path | None = None,
        delays: dict[str, tuple[float, float]] | None = None,
        backoffs: dict[str, tuple[float, ...]] | None = None,
    ):
        self.delay_min = max(0.0, delay_min)
        self.delay_max = max(self.delay_min, delay_max)
        self.default_budget = default_budget
        self.budgets = budgets or {}
        self.recent_days = recent_days
        self.image_delay_min = max(0.0, image_delay_min)
        self.image_delay_max = max(self.image_delay_min, image_delay_max)
        self.backoff_seconds = backoff_seconds
        self.max_blocks_per_run = max_blocks_per_run
        self.block_delay_factor = max(1.0, block_delay_factor)
        self.max_block_delay_seconds = max(0.0, max_block_delay_seconds)
        self.block_rest_hours = max(0.0, block_rest_hours)
        self.max_block_rest_days = max(0.0, max_block_rest_days)
        self.ignore_block_rest = ignore_block_rest
        self.state_path = state_path
        # Per-store overrides, keyed by store name; a store not listed uses the values above.
        self.delays = {
            name: (max(0.0, lo), max(max(0.0, lo), hi)) for name, (lo, hi) in (delays or {}).items()
        }
        self.backoffs = backoffs or {}
        self.robots_delays: dict[str, float] = {}  # store -> Crawl-delay from robots.txt
        self.counts: dict[str, CrawlCounts] = {}
        self._last: dict[str, float] = {}  # domain key -> monotonic time of the last request
        self._locks: dict[str, asyncio.Lock] = {}
        self._memory_bodies: dict[str, str] = {}  # used when there is no state file
        self._state = self._load_state()

    # --- state (pages fetched today, product pages fetched recently) ---
    def _load_state(self) -> dict:
        today = datetime.now(UTC).date().isoformat()
        state = {
            "day": today,
            "pages_today": {},
            "fetched_at": {},
            "category_fetched_at": {},
            "http": {},
            "blocks": {},
        }
        if self.state_path is not None and Path(self.state_path).exists():
            try:
                saved = json.loads(Path(self.state_path).read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                logger.warning("Ignoring unreadable crawl state %s: %s", self.state_path, e)
                return state
            state["fetched_at"] = saved.get("fetched_at", {})
            for key in ("category_fetched_at", "http"):
                value = saved.get(key, {})  # a file from before these were kept has no key
                if isinstance(value, dict):
                    state[key] = value
            blocks = saved.get("blocks", {})  # a file from before blocks were kept has no key
            if isinstance(blocks, dict):
                state["blocks"] = {k: v for k, v in blocks.items() if isinstance(v, dict)}
            if saved.get("day") == today:
                state["pages_today"] = saved.get("pages_today", {})
        return state

    def save_state(self) -> None:
        if self.state_path is None:
            return
        self._clear_blocks_of_clean_stores()
        cutoff = time.time() - self.recent_days * 86400
        self._state["fetched_at"] = {
            u: t for u, t in self._state["fetched_at"].items() if t >= cutoff
        }
        self._state["category_fetched_at"] = {
            u: t for u, t in self._state["category_fetched_at"].items() if t >= cutoff
        }
        self._state["http"] = {
            u: v
            for u, v in self._state["http"].items()
            if isinstance(v, dict) and v.get("at", 0) >= cutoff
        }
        try:
            Path(self.state_path).parent.mkdir(parents=True, exist_ok=True)
            Path(self.state_path).write_text(json.dumps(self._state), encoding="utf-8")
        except OSError as e:
            logger.warning("Could not save crawl state %s: %s", self.state_path, e)

    # --- blocks kept across runs (a blocked store rests before the next try) ---
    def rest_hours_for(self, count: int) -> float:
        """Rest after the `count`-th block in a row: block_rest_hours, doubled for each more, capped."""
        hours = self.block_rest_hours * 2 ** max(0, count - 1)
        return min(hours, self.max_block_rest_days * 24)

    def _record_block(self, store: str, reason: str) -> None:
        previous = self._state["blocks"].get(store, {})
        count = int(previous.get("count", 0)) + 1
        now = time.time()
        hours = self.rest_hours_for(count)
        self._state["blocks"][store] = {
            "at": now,
            "reason": reason,
            "count": count,
            "rest_until": now + hours * 3600,
        }
        logger.warning("[%s] Block #%d in a row: resting the store for %.0f hours", store, count, hours)

    def _clear_blocks_of_clean_stores(self) -> None:
        """A run that loaded pages for a store without one block ends that store's block count."""
        for store, counts in self.counts.items():
            if counts.fetched > 0 and counts.blocks == 0:
                self._state["blocks"].pop(store, None)

    def rest_reason(self, store: str) -> str | None:
        """Why the store must rest now (a saved block whose rest is not over), else None."""
        if self.ignore_block_rest:
            return None
        block = self._state["blocks"].get(store)
        if not block:
            return None
        until = block.get("rest_until")
        if not isinstance(until, int | float) or time.time() >= until:
            return None
        when = datetime.fromtimestamp(until, UTC).strftime("%Y-%m-%d %H:%M UTC")
        return (
            f"resting after a block until {when} "
            f"(block #{block.get('count', 1)}: {block.get('reason', 'unknown')}); "
            "use --ignore-block-rest to run it anyway"
        )

    def apply_rest(self, store: str) -> str | None:
        """Stop the store for this run before any page load when it is resting. Returns the reason."""
        reason = self.rest_reason(store)
        if reason:
            counts = self._counts(store)
            if counts.stopped_reason is None:
                counts.stopped_reason = reason
            logger.warning("[%s] Skipped for the whole run: %s", store, reason)
        return reason

    # --- pacing ---
    def _lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    async def _pace(self, key: str, low: float, high: float) -> None:
        """Wait so that requests to `key` are 'random(low, high)' seconds apart, one at a time."""
        async with self._lock(key):
            target = random.uniform(low, high)
            last = self._last.get(key)
            wait = target - (time.monotonic() - last) if last is not None else 0.0
            if wait > 0:
                logger.debug("Crawl delay %s: %.2fs", key, wait)
                await asyncio.sleep(wait)
            self._last[key] = time.monotonic()

    def _counts(self, store: str) -> CrawlCounts:
        return self.counts.setdefault(store, CrawlCounts())

    def budget_for(self, store: str) -> int | None:
        return self.budgets.get(store, self.default_budget)

    def set_robots_delay(self, store: str, seconds: float | None) -> None:
        """Keep the store's robots.txt Crawl-delay; delay_for never goes below it. Logs once."""
        if not seconds or seconds <= 0 or store in self.robots_delays:
            return
        self.robots_delays[store] = seconds
        low, high = self.delays.get(store, (self.delay_min, self.delay_max))
        if seconds > low:
            logger.info(
                "[%s] robots.txt Crawl-delay is %.1fs: using it as the minimum delay (own delay %.1f-%.1fs)",
                store, seconds, low, high,
            )
        else:
            logger.info(
                "[%s] robots.txt Crawl-delay is %.1fs: own minimum delay %.1fs is already larger",
                store, seconds, low,
            )

    def delay_for(self, store: str) -> tuple[float, float]:
        slowed = self._counts(store).slowed_delay
        low, high = slowed if slowed is not None else self.delays.get(
            store, (self.delay_min, self.delay_max)
        )
        floor = self.robots_delays.get(store, 0.0)
        return max(low, floor), max(high, floor)

    def backoff_for(self, store: str) -> tuple[float, ...]:
        return self.backoffs.get(store, self.backoff_seconds)

    def is_stopped(self, store: str) -> str | None:
        return self._counts(store).stopped_reason

    def stop(self, store: str, reason: str) -> None:
        counts = self._counts(store)
        if counts.stopped_reason is None:
            counts.stopped_reason = reason
            logger.error("[%s] Stopped for the rest of the run: %s", store, reason)

    async def before_page(self, store: str, domain: str, discovery: bool = False) -> None:
        """Call before every page load of `store`. Raises StoreStopped when it may not go on.

        A discovery load (`discovery=True`) uses the same pacing and daily budget as scraping but
        is counted apart, so the summary can show it in its own column."""
        counts = self._counts(store)
        if counts.stopped_reason:
            raise StoreStopped(store, counts.stopped_reason)
        budget = self.budget_for(store)
        used = self._state["pages_today"].get(store, 0)
        if budget is not None and used >= budget:
            self.stop(store, f"daily page budget of {budget} used")
            raise StoreStopped(store, counts.stopped_reason)
        low, high = self.delay_for(store)
        await self._pace(domain or store, low, high)
        self._state["pages_today"][store] = used + 1
        if discovery:
            counts.discovery_fetched += 1
        else:
            counts.fetched += 1

    async def before_image(self, host: str) -> None:
        """Separate, lighter pacing for image servers (for example Scene7)."""
        await self._pace(f"image:{host}", self.image_delay_min, self.image_delay_max)

    # --- blocks ---
    def _slow_down(self, store: str) -> None:
        """Raise the store's delay range by block_delay_factor (capped); it stays for the run."""
        counts = self._counts(store)
        low, high = self.delay_for(store)
        cap = self.max_block_delay_seconds
        # Never lower a range that is already above the cap.
        new_low = max(low, min(low * self.block_delay_factor, cap))
        new_high = max(high, min(high * self.block_delay_factor, cap))
        if (new_low, new_high) == (low, high):
            return
        counts.slowed_delay = (new_low, new_high)
        logger.warning(
            "[%s] Slowing down after a block: delay between pages is now %.0f-%.0fs for the rest of the run",
            store, new_low, new_high,
        )

    def _stop_blocked(self, store: str, reason: str, message: str) -> None:
        """Stop the store for a block and remember it for the next run (once per run)."""
        if self._counts(store).stopped_reason is None:
            self._record_block(store, reason)
            self._counts(store).blocked = True
        self.stop(store, message)

    async def backoff(self, store: str, attempt: int, reason: str) -> bool:
        """Record a block and wait. Returns True if the caller may retry, False when the
        store is now stopped (retries used up, or max_blocks_per_run reached for the whole run)."""
        counts = self._counts(store)
        counts.blocks += 1  # the run count: a good page load never resets it
        limit = self.max_blocks_per_run
        if limit is not None and counts.blocks >= limit:
            self._stop_blocked(store, reason, f"blocked ({reason}); {counts.blocks} blocks in this run")
            return False
        self._slow_down(store)
        waits = self.backoff_for(store)
        if attempt >= len(waits):
            self._stop_blocked(store, reason, f"blocked ({reason}); gave up after {attempt} retries")
            return False
        wait = waits[attempt]
        logger.warning("[%s] Blocked (%s). Backing off %.0fs ...", store, reason, wait)
        await asyncio.sleep(wait)
        return True

    # --- recently fetched pages ---
    @staticmethod
    def _key(url: str) -> str:
        return urldefrag(url.strip())[0].rstrip("/")

    def recently_fetched(self, url: str, days: float | None = None) -> bool:
        """True when `url` was marked within `days` (default: recent_days)."""
        fetched = self._state["fetched_at"].get(self._key(url))
        window = self.recent_days if days is None else days
        return fetched is not None and time.time() - fetched < window * 86400

    def should_skip(self, store: str, url: str) -> bool:
        """True (and counted as skipped) when the page was fetched within recent_days."""
        if self.recently_fetched(url):
            self._counts(store).skipped += 1
            return True
        return False

    def mark_fetched(self, url: str) -> None:
        self._state["fetched_at"][self._key(url)] = time.time()

    # --- category pages: skipped while the sitemap says they did not change ---
    @staticmethod
    def parse_lastmod(value: str | None) -> float | None:
        """Sitemap lastmod (W3C date or datetime) as a UTC timestamp; None when unreadable."""
        if not value:
            return None
        text = value.strip()
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return moment.timestamp()

    def should_skip_unchanged(self, store: str, url: str, lastmod: str | None) -> bool:
        """True (and counted as skipped) when the sitemap lastmod is not newer than the last
        good fetch of the page, and that fetch is within recent_days. The window keeps every
        page re-fetched often enough that the stale-item delete does not remove its products."""
        modified = self.parse_lastmod(lastmod)
        fetched = self._state["category_fetched_at"].get(self._key(url))
        if modified is None or fetched is None:
            return False
        if time.time() - fetched >= self.recent_days * 86400 or modified > fetched:
            return False
        self._counts(store).skipped += 1
        return True

    def mark_category_fetched(self, url: str) -> None:
        """Call after a category page gave products (a good fetch)."""
        self._state["category_fetched_at"][self._key(url)] = time.time()

    # --- plain HTTP (sitemaps, robots.txt): ETag / Last-Modified, saved text for a 304 ---
    def _body_path(self, url: str) -> Path | None:
        if self.state_path is None:
            return None
        name = hashlib.sha256(url.encode()).hexdigest()[:24] + ".txt"
        return Path(self.state_path).with_suffix("").with_name(
            Path(self.state_path).stem + "_http"
        ) / name

    def conditional_headers(self, url: str) -> dict[str, str]:
        """If-None-Match / If-Modified-Since from the last answer, only when its text is kept."""
        saved = self._state["http"].get(url)
        if not isinstance(saved, dict) or self.cached_body(url) is None:
            return {}
        headers = {}
        if saved.get("etag"):
            headers["If-None-Match"] = saved["etag"]
        if saved.get("last_modified"):
            headers["If-Modified-Since"] = saved["last_modified"]
        return headers

    def remember_http(self, url: str, headers, body: str) -> None:
        """Keep the validators of a 200 answer (in the state file) and its text (next to it)."""
        etag = headers.get("ETag")
        last_modified = headers.get("Last-Modified")
        if not etag and not last_modified:
            self._state["http"].pop(url, None)
            return
        self._state["http"][url] = {"etag": etag, "last_modified": last_modified, "at": time.time()}
        path = self._body_path(url)
        if path is None:
            self._memory_bodies[url] = body
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        except OSError as e:
            logger.warning("Could not keep the text of %s: %s", url, e)
            self._state["http"].pop(url, None)

    def cached_body(self, url: str) -> str | None:
        """The text saved with the validators, or None."""
        if url not in self._state["http"]:
            return None
        path = self._body_path(url)
        if path is None:
            return self._memory_bodies.get(url)
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            return None


def domain_of(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


def empty_result_reason(
    status: int | None, title: str | None, body: str | None, link_count: int
) -> str:
    """One-line reason a page gave no category URLs: a block, no links, or links that were not categories."""
    blocked = block_reason(status, title, body)
    if blocked:
        return f"blocked: {blocked}, title {title!r}"
    if link_count == 0:
        return f"page has no links (HTTP {status}, title {title!r})"
    return f"page has {link_count} links but none look like categories (HTTP {status}, title {title!r})"
