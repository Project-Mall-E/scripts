"""Image URLs from a listing card: lazy-load attributes, placeholders, size variants."""

import re
from collections.abc import Callable, Iterable
from urllib.parse import parse_qsl, urlsplit

from ..utils.urls import abs_url

# Attributes on <img> and <source> that can hold the real photo of a lazy-loaded card.
DEFAULT_ATTRS = ("src", "data-src", "srcset", "data-srcset")
_SRCSET_ATTRS = ("srcset", "data-srcset")

# File names that are spacer images, not photos: 1x1.gif, spacer.png, blank.gif, pixel.png ...
_PLACEHOLDER_NAME_RE = re.compile(
    r"(?:^|[/_.-])(?:1x1|spacer|blank|pixel|transparent|placeholder)[^/]*\.(?:gif|png)$",
    re.IGNORECASE,
)
_SCENE7_RE = re.compile(r"/is/(?:image|content)/([^/?]+)/([^/?]+)")
_WIDTH_PARAMS = ("wid", "w", "width")
_POLICY_RANK = {"xsmall": 1, "small": 2, "medium": 3, "large": 4, "xlarge": 5, "zoom": 6}


def is_placeholder(url: str | None) -> bool:
    """True for empty values, data: URIs and spacer images (1x1 gif and the like)."""
    if not url:
        return True
    value = url.strip()
    if not value or value.startswith("#") or value.lower().startswith(("data:", "about:")):
        return True
    return _PLACEHOLDER_NAME_RE.search(urlsplit(value).path) is not None


def asset_id(url: str) -> str:
    """Key shared by size variants of one photo.

    Scene7 URLs (`/is/image/<company>/<asset>?...`) use company and asset: the query only
    picks the size or format. Other URLs use the URL without its query.
    """
    parts = urlsplit(url)
    match = _SCENE7_RE.search(parts.path)
    if match:
        return f"{parts.netloc.lower()}/{match.group(1)}/{match.group(2)}"
    return f"{parts.netloc.lower()}{parts.path}" if parts.path else url


def _url_size(url: str) -> int:
    """Size hint from the URL query: width parameter, policy name or Scene7 macro name."""
    query = urlsplit(url).query
    pairs = parse_qsl(query, keep_blank_values=True)
    params = {k.lower(): v for k, v in pairs}
    for name in _WIDTH_PARAMS:
        value = params.get(name, "")
        if value.isdigit():
            return int(value)
    text = query.lower()
    policy = params.get("policy", "")
    for key in sorted(_POLICY_RANK, key=len, reverse=True):
        if key in policy.lower():
            return _POLICY_RANK[key] * 100
    if "desktop" in text or "large" in text or "zoom" in text:
        return 200
    if "mobile" in text or "small" in text or "thumb" in text:
        return 100
    return 0


def _srcset_candidates(value: str) -> list[tuple[str, int]]:
    """(url, size) pairs from a srcset value: 'a.jpg 400w, b.jpg 2x'."""
    result = []
    for candidate in value.split(","):
        parts = candidate.split()
        if not parts:
            continue
        size = 0
        if len(parts) > 1:
            descriptor = parts[1].lower()
            number = descriptor[:-1]
            if descriptor.endswith("w") and number.isdigit():
                size = int(number)
            elif descriptor.endswith("x"):
                try:
                    size = int(float(number) * 100)
                except ValueError:
                    size = 0
        result.append((parts[0], size))
    return result


def _tag_candidates(tag, attrs: Iterable[str]) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for attr in attrs:
        raw = tag.get(attr)
        if not raw or not isinstance(raw, str):
            continue
        if attr in _SRCSET_ATTRS:
            found.extend(_srcset_candidates(raw))
        else:
            found.append((raw, 0))
    return found


def collect_image_urls(
    card,
    base_url: str,
    attrs: Iterable[str] = DEFAULT_ATTRS,
    keep: Callable[[str], bool] | None = None,
) -> list[str]:
    """Absolute photo URLs from a card, one per photo, largest size, in DOM order.

    Reads the attributes in `attrs` from every <img> and from the <source> tags of a
    <picture>. Drops placeholders. `keep` is an optional store rule: a URL is used only when
    keep(url) is true. Size variants of one photo (same asset id) count once; the variant
    with the largest width hint wins, and on a tie the <img> tag wins over a <source>, then
    the earlier one.
    """
    attrs = tuple(attrs)
    best: dict[str, tuple[tuple[int, int], str]] = {}
    for tag in card.find_all(["img", "source"]):
        from_img = 1 if tag.name == "img" else 0
        for raw, descriptor in _tag_candidates(tag, attrs):
            if is_placeholder(raw):
                continue
            url = abs_url(raw, base_url)
            if not url or (keep is not None and not keep(url)):
                continue
            rank = (descriptor or _url_size(url), from_img)
            key = asset_id(url)
            if key not in best or rank > best[key][0]:
                # A dict keeps the first insertion position, so DOM order is by first sighting.
                best[key] = (rank, url)
    return [url for _, url in best.values()]
