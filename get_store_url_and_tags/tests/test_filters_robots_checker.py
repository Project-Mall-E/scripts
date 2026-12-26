"""Tests for filters.robots_checker."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from get_store_url_and_tags.filters.robots_checker import RobotsChecker


def test_get_robots_url() -> None:
    c = RobotsChecker()
    assert c._get_robots_url("https://example.com/page") == "https://example.com/robots.txt"


def test_get_domain() -> None:
    c = RobotsChecker()
    assert c._get_domain("https://example.com/path") == "example.com"


class FakeResponse:
    def __init__(self, status: int, body: str = ""):
        self.status = status
        self._body = body

    async def text(self) -> str:
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None


class FakeSession:
    """Stands in for aiohttp.ClientSession. `plan` is one outcome per request, in order."""

    def __init__(self, plan: list):
        self.plan = list(plan)
        self.calls: list[dict] = []

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        outcome = self.plan.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None


def _checker(plan: list, **kwargs) -> tuple[RobotsChecker, FakeSession]:
    session = FakeSession(plan)
    c = RobotsChecker(base_delay=0.0, **kwargs)
    return c, session


async def _fetch(c: RobotsChecker, session: FakeSession):
    with patch(
        "get_store_url_and_tags.filters.robots_checker.aiohttp.ClientSession",
        return_value=session,
    ):
        return await c._fetch_robots("example.com", "https://example.com/robots.txt")


@pytest.mark.asyncio
async def test_200_parses_rules_and_caches() -> None:
    c, session = _checker([FakeResponse(200, "User-agent: *\nDisallow: /admin\n")])
    parser1 = await _fetch(c, session)
    parser2 = await _fetch(c, session)
    assert parser1 is not None and parser2 is parser1
    assert len(session.calls) == 1
    assert parser1.can_fetch("https://example.com/shop", "ClothingAggregatorBot") is True
    assert parser1.can_fetch("https://example.com/admin", "ClothingAggregatorBot") is False


@pytest.mark.asyncio
async def test_404_allows_all_without_retry() -> None:
    c, session = _checker([FakeResponse(404)])
    assert await _fetch(c, session) is None
    assert len(session.calls) == 1
    with patch.object(c, "_parsers", {"example.com": None}):
        assert await c.is_allowed("https://example.com/admin") is True


@pytest.mark.asyncio
async def test_503_retries_then_disallows_all_with_warning(caplog) -> None:
    c, session = _checker([FakeResponse(503)] * 3, max_retries=2)
    with caplog.at_level("WARNING"):
        parser = await _fetch(c, session)
    assert len(session.calls) == 3  # first try plus max_retries
    assert parser is not None
    assert parser.can_fetch("https://example.com/", "ClothingAggregatorBot") is False
    assert any("disallowing all" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_503_then_200_recovers() -> None:
    c, session = _checker([FakeResponse(503), FakeResponse(200, "User-agent: *\nDisallow:\n")])
    parser = await _fetch(c, session)
    assert parser is not None
    assert parser.can_fetch("https://example.com/x", "ClothingAggregatorBot") is True
    assert len(session.calls) == 2


@pytest.mark.asyncio
async def test_timeout_disallows_all() -> None:
    c, session = _checker([TimeoutError()] * 2, max_retries=1)
    parser = await _fetch(c, session)
    assert len(session.calls) == 2
    assert parser is not None
    assert parser.can_fetch("https://example.com/", "ClothingAggregatorBot") is False


@pytest.mark.asyncio
async def test_connection_error_disallows_all_through_is_allowed() -> None:
    c, session = _checker([OSError("refused")], max_retries=0)
    with patch(
        "get_store_url_and_tags.filters.robots_checker.aiohttp.ClientSession",
        return_value=session,
    ):
        assert await c.is_allowed("https://example.com/page") is False


@pytest.mark.asyncio
async def test_configured_agent_is_sent_and_matched() -> None:
    body = "User-agent: MyBot\nDisallow: /private\n\nUser-agent: *\nDisallow:\n"
    c, session = _checker([FakeResponse(200, body)], agent="MyBot")
    with patch(
        "get_store_url_and_tags.filters.robots_checker.aiohttp.ClientSession",
        return_value=session,
    ):
        assert await c.is_allowed("https://example.com/private") is False
        assert await c.is_allowed("https://example.com/open") is True
    assert session.calls[0]["headers"] == {"User-Agent": "MyBot"}


@pytest.mark.asyncio
async def test_is_allowed_no_parser() -> None:
    c = RobotsChecker()
    with patch.object(c, "_fetch_robots", new_callable=AsyncMock, return_value=None):
        allowed = await c.is_allowed("https://example.com/page")
        assert allowed is True


@pytest.mark.asyncio
async def test_is_allowed_parser_allows() -> None:
    c = RobotsChecker()
    mock_parser = MagicMock()
    mock_parser.can_fetch.return_value = True
    with patch.object(c, "_fetch_robots", new_callable=AsyncMock, return_value=mock_parser):
        allowed = await c.is_allowed("https://example.com/page")
        assert allowed is True


@pytest.mark.asyncio
async def test_is_allowed_parser_blocks() -> None:
    c = RobotsChecker()
    mock_parser = MagicMock()
    mock_parser.can_fetch.return_value = False
    with patch.object(c, "_fetch_robots", new_callable=AsyncMock, return_value=mock_parser):
        allowed = await c.is_allowed("https://example.com/admin")
        assert allowed is False


@pytest.mark.asyncio
async def test_filter_allowed() -> None:
    c = RobotsChecker()
    with patch.object(c, "is_allowed", new_callable=AsyncMock, side_effect=[True, False, True]):
        urls = ["https://a.com/1", "https://a.com/2", "https://a.com/3"]
        result = await c.filter_allowed(urls)
        assert result == ["https://a.com/1", "https://a.com/3"]


async def _allowed(rules: str, urls: list[str]) -> list[str]:
    """The URLs of `urls` that a robots.txt with these `*` group rules allows."""
    c, session = _checker([FakeResponse(200, f"User-agent: *\n{rules}")])
    urls = [f"https://example.com{path}" for path in urls]
    with patch(
        "get_store_url_and_tags.filters.robots_checker.aiohttp.ClientSession",
        return_value=session,
    ):
        return [u.removeprefix("https://example.com") for u in await c.filter_allowed(urls)]


@pytest.mark.parametrize(
    ("rule", "blocked", "allowed"),
    [
        ("*/w/*-*z*z*z*z*z", "/w/womens-5e1x6z1z2z3z4z5", "/w/womens-tops-9om13z2"),
        ("*/p/", "/us/p/shirt", "/us/w/pants"),
        ("*/member/inbox", "/us/member/inbox", "/us/member/profile"),
        ("/collections/*sort_by*", "/collections/tops?sort_by=price", "/collections/tops"),
        ("*?*sort=", "/shop/jeans?page=2&sort=new", "/shop/jeans?page=2"),
        ("/*.pdf$", "/docs/size.pdf", "/docs/size.pdf?v=2"),
        ("/kr/en$", "/kr/en", "/kr/english"),
    ],
)
async def test_wildcard_rules(rule: str, blocked: str, allowed: str) -> None:
    assert await _allowed(f"Disallow: {rule}\n", [blocked, allowed]) == [allowed]


@pytest.mark.parametrize(
    "rules",
    [
        "Disallow: /shop\nAllow: /shop/women\n",
        "Allow: /shop/women\nDisallow: /shop\n",
        "Disallow: /shop\nAllow: /*/women\n",
    ],
)
async def test_longest_matching_rule_wins(rules: str) -> None:
    assert await _allowed(rules, ["/shop/women", "/shop/men"]) == ["/shop/women"]


async def test_longer_disallow_beats_shorter_allow() -> None:
    rules = "Allow: /shop\nDisallow: /shop/sale\n"
    assert await _allowed(rules, ["/shop/sale", "/shop/new"]) == ["/shop/new"]


async def test_rules_after_a_blank_line_count() -> None:
    assert await _allowed("\nDisallow: /cart\n", ["/cart", "/shop"]) == ["/shop"]


async def test_byte_order_mark_does_not_hide_the_first_group() -> None:
    c, session = _checker([FakeResponse(200, "\ufeffUser-agent: *\nDisallow: /cart\n")])
    parser = await _fetch(c, session)
    assert parser.can_fetch("https://example.com/cart", "ClothingAggregatorBot") is False


async def test_unreadable_robots_gives_no_crawl_delay() -> None:
    c, session = _checker([FakeResponse(503)], max_retries=0)
    with patch(
        "get_store_url_and_tags.filters.robots_checker.aiohttp.ClientSession",
        return_value=session,
    ):
        assert await c.crawl_delay("https://example.com/") is None


@pytest.mark.parametrize("status", [401, 403])
async def test_refused_robots_blocks_without_retry_and_says_why(status: int, caplog) -> None:
    c, session = _checker([FakeResponse(status)])
    with (
        caplog.at_level("WARNING"),
        patch(
            "get_store_url_and_tags.filters.robots_checker.aiohttp.ClientSession",
            return_value=session,
        ),
    ):
        assert await c.is_allowed("https://www.example.com/shop") is False
        reason = await c.refusal("https://www.example.com/other")
    assert reason == f"robots.txt for www.example.com answered HTTP {status}"
    assert len(session.calls) == 1
    assert any(reason in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("status", [404, 410])
async def test_missing_robots_allows_all(status: int) -> None:
    c, session = _checker([FakeResponse(status)])
    with patch(
        "get_store_url_and_tags.filters.robots_checker.aiohttp.ClientSession",
        return_value=session,
    ):
        assert await c.is_allowed("https://example.com/shop") is True
        assert await c.refusal("https://example.com/shop") is None


@pytest.mark.parametrize("status", [401, 403])
async def test_rules_read_by_hand_lift_the_refusal_for_that_domain_only(status: int) -> None:
    c, session = _checker([FakeResponse(status)] * 2, read_by_hand=["example.com"])
    with patch(
        "get_store_url_and_tags.filters.robots_checker.aiohttp.ClientSession",
        return_value=session,
    ):
        assert await c.is_allowed("https://www.example.com/shop") is True
        assert await c.refusal("https://www.example.com/shop") is None
        assert await c.is_allowed("https://notexample.com/shop") is False


async def test_rules_read_by_hand_do_not_lift_a_server_error() -> None:
    c, session = _checker([FakeResponse(503)], max_retries=0, read_by_hand=["example.com"])
    with patch(
        "get_store_url_and_tags.filters.robots_checker.aiohttp.ClientSession",
        return_value=session,
    ):
        assert await c.is_allowed("https://example.com/shop") is False
