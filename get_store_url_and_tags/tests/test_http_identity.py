"""Plain HTTP requests send the identity chosen in Settings, never a hard-coded string."""

import re
from pathlib import Path

import pytest

from get_store_url_and_tags.config import Settings
from get_store_url_and_tags.discovery.sitemap import SitemapDiscovery
from get_store_url_and_tags.filters.robots_checker import RobotsChecker

PACKAGE = Path(__file__).resolve().parent.parent


def test_http_agent_follows_http_identity() -> None:
    settings = Settings(robots_agent="RobotsName", user_agent="Full Browser/9.9")
    assert settings.http_agent == "RobotsName"
    settings.http_identity = "user_agent"
    assert settings.http_agent == "Full Browser/9.9"


def test_http_identity_rejects_unknown_value() -> None:
    with pytest.raises(ValueError):
        _ = Settings(http_identity="other").http_agent


@pytest.mark.asyncio
async def test_sitemap_session_header_is_configured_value() -> None:
    discovery = SitemapDiscovery(user_agent="Configured-Agent/7")
    session = await discovery._get_session()
    try:
        assert session.headers["User-Agent"] == "Configured-Agent/7"
    finally:
        await discovery.close()


def test_robots_request_agent_is_separate_from_rule_agent() -> None:
    checker = RobotsChecker(agent="RuleToken", request_agent="Sent/1")
    assert checker.agent == "RuleToken"
    assert checker.request_agent == "Sent/1"


def test_no_hard_coded_bot_user_agent_in_code() -> None:
    """Fails if a request path sets a literal User-Agent string instead of a setting."""
    literal = re.compile(r"""["']User-Agent["']\s*:\s*["']""", re.IGNORECASE)
    bad = [
        str(path.relative_to(PACKAGE))
        for path in PACKAGE.rglob("*.py")
        if "tests" not in path.parts
        and ".venv" not in path.parts
        and literal.search(path.read_text())
    ]
    assert bad == []
