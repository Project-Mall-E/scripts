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
    assert parser1.can_fetch("ClothingAggregatorBot", "https://example.com/shop") is True
    assert parser1.can_fetch("ClothingAggregatorBot", "https://example.com/admin") is False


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
    assert parser.can_fetch("ClothingAggregatorBot", "https://example.com/") is False
    assert any("disallowing all" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_503_then_200_recovers() -> None:
    c, session = _checker([FakeResponse(503), FakeResponse(200, "User-agent: *\nDisallow:\n")])
    parser = await _fetch(c, session)
    assert parser is not None
    assert parser.can_fetch("ClothingAggregatorBot", "https://example.com/x") is True
    assert len(session.calls) == 2


@pytest.mark.asyncio
async def test_timeout_disallows_all() -> None:
    c, session = _checker([TimeoutError()] * 2, max_retries=1)
    parser = await _fetch(c, session)
    assert len(session.calls) == 2
    assert parser is not None
    assert parser.can_fetch("ClothingAggregatorBot", "https://example.com/") is False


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


def test_clear_cache() -> None:
    c = RobotsChecker()
    c._parsers["example.com"] = MagicMock()
    c.clear_cache()
    assert len(c._parsers) == 0
