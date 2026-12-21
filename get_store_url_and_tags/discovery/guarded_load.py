"""One page load for discovery, behind the crawl guard (same pacing, budget and block rules as scraping)."""

from playwright.async_api import Page

from ..utils.crawl_guard import CrawlGuard, StoreStopped, block_reason, domain_of
from ..utils.logger import get_logger

logger = get_logger(__name__)


async def guarded_goto(
    page: Page,
    guard: CrawlGuard,
    store_name: str,
    url: str,
    load_timeout_ms: float,
):
    """Load `url` after the guard allows it; return the response.

    Every attempt counts as a discovery page in the store's daily budget. A block (HTTP 403/429 or a
    bot-check page) goes to `guard.backoff`: it waits and the load is tried again, until the guard
    stops the store. Raises StoreStopped when the store is stopped, out of budget or resting.
    """
    attempt = 0
    while True:
        await guard.before_page(store_name, domain_of(url), discovery=True)
        response = await page.goto(url, wait_until="domcontentloaded", timeout=load_timeout_ms)
        reason = await _page_block_reason(page, response)
        if reason is None:
            return response
        if not await guard.backoff(store_name, attempt, reason):
            raise StoreStopped(store_name, guard.is_stopped(store_name) or reason)
        attempt += 1


async def _page_block_reason(page: Page, response) -> str | None:
    status = getattr(response, "status", None)
    try:
        title = await page.title()
    except Exception:
        title = None
    try:
        body = await page.content()
    except Exception:
        body = None
    return block_reason(
        status if isinstance(status, int) else None,
        title if isinstance(title, str) else None,
        body if isinstance(body, str) else None,
    )
