"""Shared URL helpers. Pure standard library: safe for scrapers to import."""

from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

_SKIPPED_SCHEMES = ("javascript:", "mailto:", "tel:", "data:")
_TRACKING_PARAMS = {"gclid", "fbclid"}


def abs_url(href: str | None, base: str) -> str | None:
    """Resolve href against base. Return None for links that are not pages."""
    if not href:
        return None
    href = href.strip()
    if not href or href.startswith("#") or href.lower().startswith(_SKIPPED_SCHEMES):
        return None
    return urljoin(base, href)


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
