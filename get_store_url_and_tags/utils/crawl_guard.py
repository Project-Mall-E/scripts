"""Polite crawling: per-store pacing, bot-check stop, daily page budget, recent-page skip.

The scraper asks the guard before each page load. The guard never hides who is crawling;
it only slows down, skips and stops.

Two runs may share one state file. A guard never writes its own copy over the file: it reads
the file again under a lock and adds only what it did itself.
"""

import asyncio
import hashlib
import json
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar
from urllib.parse import urldefrag, urlparse

from .logger import get_logger
from .shared_file import locked, write_atomic

logger = get_logger(__name__)

T = TypeVar("T")

BLOCK_STATUSES = frozenset({403, 429})
# A page under this many bytes is small enough to be a block page.
DEFAULT_SUSPECT_BLOCK_BYTES = 20_000
# Lower-case text in the page title that means a bot check, not a store page.
CHALLENGE_TITLE_MARKERS = (
    "client challenge",
    "just a moment",
    "access denied",
    "attention required",
    "are you a robot",
    "verify you are human",
    "pardon our interruption",
    "access to this page has been denied",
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
    stripped = (title or "").strip()
    lowered = stripped.lower()
    for marker in CHALLENGE_TITLE_MARKERS:
        if marker in lowered:
            return f"bot check page ({stripped!r})"
    return None


def loaded_page_block_reason(
    status: int | None, title: str | None, html: str, suspect_block_bytes: int
) -> str | None:
    """block_reason for a loaded listing or product page. The body markers count only on a page
    under suspect_block_bytes: a full store page can load a bot-check service's script."""
    small = len(html.encode("utf-8")) < suspect_block_bytes
    return block_reason(status, title, html if small else None)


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


# How long the last try of a category page is kept. It only orders the next run, so it is kept
# longer than the recent-page window that decides which pages are skipped.
CATEGORY_ORDER_DAYS = 60.0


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
        # What this run did and has not written to the file yet.
        self._new_pages: dict[str, int] = {}
        self._new_pages_day = ""
        self._new_blocks: dict[str, dict] = {}
        self._new_marks: dict[str, dict[str, float]] = {
            "fetched_at": {},
            "category_fetched_at": {},
            "category_tried_at": {},
        }
        self._new_http: dict[str, dict | None] = {}  # None: forget the URL's validators
        self._first_load: dict[str, float] = {}  # store -> time of this run's first page load
        self._state = self._load_state()

    # --- state (pages fetched today, product pages fetched recently) ---
    @staticmethod
    def _empty_state() -> dict:
        return {
            "day": datetime.now(UTC).date().isoformat(),
            "pages_today": {},
            "fetched_at": {},
            "category_fetched_at": {},
            "category_tried_at": {},
            "http": {},
            "blocks": {},
        }

    def _read_state(self) -> dict:
        """The state in the file. Raises OSError when the file is there but cannot be read."""
        state = self._empty_state()
        if self.state_path is None or not Path(self.state_path).exists():
            return state
        try:
            saved = json.loads(Path(self.state_path).read_text(encoding="utf-8"))
        except ValueError as e:
            logger.warning("Ignoring unreadable crawl state %s: %s", self.state_path, e)
            return state
        state["fetched_at"] = saved.get("fetched_at", {})
        for key in ("category_fetched_at", "category_tried_at", "http"):
            value = saved.get(key, {})  # a file from before these were kept has no key
            if isinstance(value, dict):
                state[key] = value
        blocks = saved.get("blocks", {})  # a file from before blocks were kept has no key
        if isinstance(blocks, dict):
            state["blocks"] = {k: v for k, v in blocks.items() if isinstance(v, dict)}
        if saved.get("day") == state["day"]:
            state["pages_today"] = saved.get("pages_today", {})
        return state

    def _load_state(self) -> dict:
        try:
            return self._read_state()
        except OSError as e:
            logger.warning("Ignoring unreadable crawl state %s: %s", self.state_path, e)
            return self._empty_state()

    def _add_new_counts(self, state: dict) -> None:
        """Put this run's unwritten page counts and blocks on top of the state from the file."""
        if self._new_pages_day == state["day"]:
            for store, pages in self._new_pages.items():
                state["pages_today"][store] = state["pages_today"].get(store, 0) + pages
        for store, block in self._new_blocks.items():
            if block["at"] >= state["blocks"].get(store, {}).get("at", 0):
                state["blocks"][store] = block

    def _add_new_marks(self, state: dict) -> None:
        """The same for fetch marks and HTTP validators, which go to the file only at the end:
        products are saved at the end, so a killed run must not leave its pages marked as read."""
        for key, marks in self._new_marks.items():
            for url, at in marks.items():
                state[key][url] = max(at, state[key].get(url, 0))
        for url, validators in self._new_http.items():
            if validators is None:
                state["http"].pop(url, None)
            else:
                state["http"][url] = validators

    def _forget_new_marks(self) -> None:
        for marks in self._new_marks.values():
            marks.clear()
        self._new_http.clear()

    def _prune(self, state: dict) -> None:
        cutoff = time.time() - self.recent_days * 86400
        for key in ("fetched_at", "category_fetched_at"):
            state[key] = {u: t for u, t in state[key].items() if t >= cutoff}
        order_cutoff = time.time() - max(self.recent_days, CATEGORY_ORDER_DAYS) * 86400
        state["category_tried_at"] = {
            u: t for u, t in state["category_tried_at"].items() if t >= order_cutoff
        }
        state["http"] = {
            u: v
            for u, v in state["http"].items()
            if isinstance(v, dict) and v.get("at", 0) >= cutoff
        }

    def _update(self, change: Callable[[dict], T], final: bool = False) -> T:
        """Apply `change` to the newest state and write it, with the file locked.

        `change` gets the state and records what it did in the `_new_*` fields, so that a
        failed write is tried again with the next update. `final` also writes the fetch marks."""
        if self.state_path is None:
            return change(self._state)
        path = Path(self.state_path)
        changed = False
        try:
            with locked(path):
                state = self._read_state()
                self._add_new_counts(state)
                if final:
                    self._add_new_marks(state)
                result = change(state)
                changed = True
                self._prune(state)
                if not final:  # this run still needs its own marks, which are not in the file
                    self._state = {
                        **state,
                        **{k: dict(state[k]) for k in (*self._new_marks, "http")},
                    }
                    self._add_new_marks(self._state)
                else:
                    self._state = state
                write_atomic(path, json.dumps(state))
                self._new_pages.clear()
                self._new_blocks.clear()
                if final:
                    self._forget_new_marks()
        except OSError as e:
            logger.warning("Could not save crawl state %s: %s", self.state_path, e)
            if not changed:
                result = change(self._state)
        return result

    def save_state(self) -> None:
        if self.state_path is not None:
            self._update(self._clear_blocks_of_clean_stores, final=True)

    # --- blocks kept across runs (a blocked store rests before the next try) ---
    def rest_hours_for(self, count: int) -> float:
        """Rest after the `count`-th block in a row: block_rest_hours, doubled for each more, capped."""
        hours = self.block_rest_hours * 2 ** max(0, count - 1)
        return min(hours, self.max_block_rest_days * 24)

    def _record_block(self, store: str, reason: str) -> None:
        """Write the block to the file now, counting on from the block that is there."""

        def add(state: dict) -> None:
            count = int(state["blocks"].get(store, {}).get("count", 0)) + 1
            now = time.time()
            hours = self.rest_hours_for(count)
            block = {"at": now, "reason": reason, "count": count, "rest_until": now + hours * 3600}
            state["blocks"][store] = self._new_blocks[store] = block
            logger.warning(
                "[%s] Block #%d in a row: resting the store for %.0f hours", store, count, hours
            )

        self._update(add)

    def _clear_blocks_of_clean_stores(self, state: dict) -> None:
        """A run that loaded pages for a store without one block ends that store's block count.

        A block newer than the run's first page of the store came from another run: it stays."""
        for store, counts in self.counts.items():
            block = state["blocks"].get(store)
            if not block or counts.fetched == 0 or counts.blocks > 0:
                continue
            if block.get("at", 0) < self._first_load[store]:
                del state["blocks"][store]

    def rest_reason(self, store: str, state: dict | None = None) -> str | None:
        """Why the store must rest now (a saved block whose rest is not over), else None."""
        if self.ignore_block_rest:
            return None
        block = (state or self._state)["blocks"].get(store)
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
        if self.state_path is not None:  # another run may have recorded a block
            try:
                state = self._read_state()
            except OSError as e:
                logger.warning("Could not read crawl state %s: %s", self.state_path, e)
            else:
                self._add_new_counts(state)
                self._add_new_marks(state)
                self._state = state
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
                store,
                seconds,
                low,
                high,
            )
        else:
            logger.info(
                "[%s] robots.txt Crawl-delay is %.1fs: own minimum delay %.1fs is already larger",
                store,
                seconds,
                low,
            )

    def delay_for(self, store: str) -> tuple[float, float]:
        slowed = self._counts(store).slowed_delay
        low, high = (
            slowed
            if slowed is not None
            else self.delays.get(store, (self.delay_min, self.delay_max))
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
        self._stop_if_not_allowed(store, self._state)
        low, high = self.delay_for(store)
        await self._pace(domain or store, low, high)
        # Check again with the file locked: another run may have used the last page or been
        # blocked while this one waited.
        self._update(lambda state: self._take_page(store, state))
        if discovery:
            counts.discovery_fetched += 1
        else:
            counts.fetched += 1

    def _stop_if_not_allowed(self, store: str, state: dict) -> None:
        """Raise StoreStopped when `state` leaves no page for the store."""
        budget = self.budget_for(store)
        reason = None
        today = state["day"] == datetime.now(UTC).date().isoformat()  # else: an old count
        if budget is not None and today and state["pages_today"].get(store, 0) >= budget:
            reason = f"daily page budget of {budget} used"
        elif store not in self._first_load or (
            state["blocks"].get(store, {}).get("at", 0) > self._first_load[store]
        ):
            reason = self.rest_reason(store, state)
        if reason:
            self.stop(store, reason)
            raise StoreStopped(store, self._counts(store).stopped_reason or reason)

    def _take_page(self, store: str, state: dict) -> None:
        """Count one page of the store's daily budget, or raise StoreStopped."""
        self._stop_if_not_allowed(store, state)
        if self._new_pages_day != state["day"]:
            self._new_pages.clear()
            self._new_pages_day = state["day"]
        self._new_pages[store] = self._new_pages.get(store, 0) + 1
        state["pages_today"][store] = state["pages_today"].get(store, 0) + 1
        self._first_load.setdefault(store, time.time())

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
            store,
            new_low,
            new_high,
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
            self._stop_blocked(
                store, reason, f"blocked ({reason}); {counts.blocks} blocks in this run"
            )
            return False
        self._slow_down(store)
        waits = self.backoff_for(store)
        if attempt >= len(waits):
            self._stop_blocked(
                store, reason, f"blocked ({reason}); gave up after {attempt} retries"
            )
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
        self._mark("fetched_at", url)

    def _mark(self, kind: str, url: str, at: float | None = None) -> None:
        key = self._key(url)
        self._state[kind][key] = self._new_marks[kind][key] = time.time() if at is None else at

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

    def mark_category_fetched(self, url: str, at: float | None = None) -> None:
        """Call after a category page gave products (a good fetch). ``at`` is when the page was
        read, for a caller that marks it later; default: now."""
        at = time.time() if at is None else at
        self._mark("category_fetched_at", url, at)
        self._mark("category_tried_at", url, at)

    def mark_category_tried(self, url: str) -> None:
        """Call for a category page that was tried and gave no products. It moves the page back
        in the order of the next run and does not let the page be skipped as unchanged."""
        self._mark("category_tried_at", url)

    def category_last_read(self, url: str) -> float:
        """When the category page was last tried or gave products; 0 when it never was.
        A state file from before tries were kept has only the fetch time."""
        key = self._key(url)
        return max(
            self._state["category_tried_at"].get(key, 0.0),
            self._state["category_fetched_at"].get(key, 0.0),
        )

    # --- plain HTTP (sitemaps, robots.txt): ETag / Last-Modified, saved text for a 304 ---
    def _body_path(self, url: str) -> Path | None:
        if self.state_path is None:
            return None
        name = hashlib.sha256(url.encode()).hexdigest()[:24] + ".txt"
        return (
            Path(self.state_path).with_suffix("").with_name(Path(self.state_path).stem + "_http")
            / name
        )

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
            self._forget_http(url)
            return
        entry = {"etag": etag, "last_modified": last_modified, "at": time.time()}
        self._state["http"][url] = self._new_http[url] = entry
        path = self._body_path(url)
        if path is None:
            self._memory_bodies[url] = body
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(path, body)
        except OSError as e:
            logger.warning("Could not keep the text of %s: %s", url, e)
            self._forget_http(url)

    def _forget_http(self, url: str) -> None:
        self._state["http"].pop(url, None)
        self._new_http[url] = None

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
