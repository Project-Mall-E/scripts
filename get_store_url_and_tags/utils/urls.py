"""Shared URL helpers. Pure standard library: safe for scrapers to import."""

import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

_PAGE_SCHEMES = ("http", "https")
_HOST_RE = re.compile(r"[a-z0-9._-]+|[0-9a-f:.]+")
_TRACKING_PARAMS = {"gclid", "fbclid", "icid"}


def abs_url(href: str | None, base: str) -> str | None:
    """Resolve href against base. Return None for links that are not pages."""
    if not href:
        return None
    href = href.strip()
    if not href or href.startswith("#"):
        return None
    try:
        url = urljoin(base, href)
        if url.startswith("//"):  # no base to take the scheme from
            url = "https:" + url
        scheme = urlparse(url).scheme
    except ValueError:
        return None
    return url if scheme in _PAGE_SCHEMES else None


def is_https_url(url: object) -> bool:
    """True for an https URL whose host every client reads the same way.

    A backslash, a space or a user name before the host makes a browser and urllib
    disagree about which host is meant, so those are refused.
    """
    if not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url)
        parsed.port  # noqa: B018 - raises on a port that is not a number
    except ValueError:
        return False
    netloc = parsed.netloc
    if parsed.scheme != "https" or "@" in netloc or "\\" in netloc:
        return False
    if any(c.isspace() or not c.isprintable() for c in netloc):
        return False
    return _HOST_RE.fullmatch((parsed.hostname or "").lower()) is not None


def same_site(url: str, domain: str) -> bool:
    """True when url's host is the domain itself or one of its subdomains."""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    domain = domain.lower().lstrip(".")
    return bool(host) and bool(domain) and (host == domain or host.endswith("." + domain))


def normalize_url(url: str) -> str:
    """Lowercase the host; drop the fragment, tracking parameters and trailing slash."""
    parsed = urlparse(url)
    query = urlencode(
        [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if not (k.lower().startswith("utm_") or k.lower() in _TRACKING_PARAMS)
        ]
    )
    path = parsed.path.rstrip("/")
    return urlunparse(
        parsed._replace(netloc=parsed.netloc.lower(), path=path, query=query, fragment="")
    )
