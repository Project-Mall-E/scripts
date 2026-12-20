"""Safe file names for debug dumps and saved HTML fixtures, and the HTML cleaner for fixtures."""

import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Comment

MAX_STEM_LENGTH = 80  # well under the 255-byte file name limit, leaves room for suffixes
_HASH_LENGTH = 10
_UNSAFE = re.compile(r"[^a-z0-9]+")

# Script types that carry product data: kept, because the structured parser reads them.
_DATA_SCRIPT_TYPES = frozenset({"application/ld+json", "application/json"})
_DATA_SCRIPT_IDS = frozenset({"__NEXT_DATA__"})
_TRACKING_ATTRS = ("nonce", "integrity")


def store_slug(store_name: str) -> str:
    """Lowercase letters and digits only, for example "Altar'dState" -> "altardstate"."""
    return re.sub(r"[^a-z0-9]+", "", store_name.lower()) or "store"


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:_HASH_LENGTH]


def safe_stem(text: str, max_length: int = MAX_STEM_LENGTH) -> str:
    """
    A file name stem that is always valid: lowercase words joined by "-". When the text was
    changed by cleaning or is too long, it is cut and a hash of the full text is added, so
    two different long texts never share a name.
    """
    words = _UNSAFE.sub("-", text.lower()).strip("-")
    if words and words == text and len(words) <= max_length:
        return words
    keep = max_length - _HASH_LENGTH - 1
    return f"{words[:keep].rstrip('-')}-{_hash(text)}".lstrip("-")


def dump_file_name(url: str, suffix: str = "-dump.html") -> str:
    """Debug dump name for a page URL. The hash covers the whole URL, query string included."""
    parts = urlsplit(url)
    words = _UNSAFE.sub("-", f"{parts.netloc}{parts.path}".lower()).strip("-")
    return f"{words[: MAX_STEM_LENGTH - _HASH_LENGTH - 1].rstrip('-')}-{_hash(url)}{suffix}".lstrip(
        "-"
    )


def fixture_file_name(url: str) -> str:
    """Fixture name for a category page URL: the last two path words, hashed when long."""
    parts = urlsplit(url)
    segments = [seg for seg in parts.path.split("/") if seg]
    return f"{safe_stem('-'.join(segments[-2:]) or parts.netloc, 60)}.html"


def clean_html_for_fixture(html: str) -> str:
    """
    Make a saved page small and free of tracking: drop scripts (except JSON data scripts),
    styles, comments, iframes, noscript, link and meta tags, inline styles and event handlers.
    The page holds no cookies or headers, so none are saved.
    """
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["script", "style", "noscript", "iframe", "link", "meta", "svg"]):
        if tag.name == "script" and (
            tag.get("type") in _DATA_SCRIPT_TYPES or tag.get("id") in _DATA_SCRIPT_IDS
        ):
            continue
        tag.decompose()
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for tag in soup.find_all(True):
        for attr in list(tag.attrs):
            if attr == "style" or attr in _TRACKING_ATTRS or attr.startswith("on"):
                del tag.attrs[attr]
    return str(soup)


def write_text_safely(path: Path, text: str) -> Path | None:
    """Write text, creating the folder. Returns the path, or None when the write failed."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError:
        return None
    return path
