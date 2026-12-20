"""--dump-item-html writes into debug_dir with a safe name, even for very long URLs."""

from pathlib import Path

from bs4 import BeautifulSoup

from get_store_url_and_tags.models import StoreLink
from get_store_url_and_tags.output import dump_discovered_urls
from get_store_url_and_tags.scraping.base import BaseScraper


def _dumps(folder: Path) -> list[Path]:
    return list(folder.glob("*-dump.html"))


class _Page:
    def __init__(self, html: str) -> None:
        self._html = html
        self.mouse = self

    async def goto(self, *a, **k) -> None: ...
    async def wheel(self, *a) -> None: ...
    async def content(self) -> str:
        return self._html


class _Scraper(BaseScraper, register=False):
    STORE_NAME = "Fake"

    def parse_html(self, soup: BeautifulSoup, tags: list[str]):
        return []


async def test_html_dump_goes_to_debug_dir_with_a_short_name_for_a_400_char_url(
    tmp_path: Path,
) -> None:
    url = "https://fake.test/c/" + "long-category/" * 30 + "?q=" + "z" * 100
    assert len(url) > 400
    await _Scraper().scrape(
        _Page("<html>x</html>"),
        url,
        [],
        dump_html=True,
        debug_dir=tmp_path,
        page_wait_seconds=0,
        scroll_delay_seconds=0,
    )
    files = _dumps(tmp_path)
    assert len(files) == 1
    assert len(files[0].name.encode()) < 255
    assert files[0].read_text() == "<html>x</html>"


async def test_html_sink_gets_the_raw_page(tmp_path: Path) -> None:
    got = []
    await _Scraper().scrape(
        _Page("<html>raw</html>"),
        "https://fake.test/c/1",
        [],
        html_sink=lambda u, h: got.append((u, h)),
        page_wait_seconds=0,
        scroll_delay_seconds=0,
    )
    assert got == [("https://fake.test/c/1", "<html>raw</html>")]


def test_url_dump_and_html_dump_share_one_directory(tmp_path: Path) -> None:
    dump_discovered_urls(
        [StoreLink(name="Altar'dState", url="https://a.test/c", tags=["x"])], tmp_path
    )
    assert [p.name for p in tmp_path.iterdir()][0].startswith("altardstate_urls_")
