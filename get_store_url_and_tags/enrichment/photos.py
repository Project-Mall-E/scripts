"""Download product photos for tagging: paced, cached on disk, polite about blocks."""

import base64
import hashlib
import logging
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from .safe_download import PhotoRefused, check_url, download

logger = logging.getLogger(__name__)

BLOCK_STATUSES = (403, 429)

Opener = Callable[[urllib.request.Request, float], bytes]


class PhotoFetcher:
    """Callable `url -> base64 str | None`, safe to call from several threads.

    - `wait(host)` runs before every download (the crawl guard's image pacing).
    - A photo is saved under `cache_dir` by URL and read from there next time (no request).
    - A 403 or 429 stops downloads for that host for the rest of the run; tagging goes on
      without the photo. Cached photos of a stopped host are still used.
    - A link or answer that is not an acceptable photo (see safe_download) is refused and
      counted in `refused`, also when a copy of that link is in the cache.
    """

    def __init__(
        self,
        cache_dir: Path | None,
        user_agent: str,
        wait: Callable[[str], None] = lambda host: None,
        timeout: float = 20,
        opener: Opener = download,
    ) -> None:
        self.cache_dir = cache_dir
        self.user_agent = user_agent
        self.wait = wait
        self.timeout = timeout
        self._opener = opener
        self._stopped: set[str] = set()
        self._lock = threading.Lock()
        self.downloads = 0
        self.cache_hits = 0
        self.refused = 0

    def _refuse(self, url: str, reason: PhotoRefused) -> None:
        with self._lock:
            self.refused += 1
        logger.warning("photo refused: %s: %r", reason, url[:200])

    def _cache_path(self, url: str) -> Path | None:
        if self.cache_dir is None:
            return None
        return self.cache_dir / hashlib.sha256(url.encode()).hexdigest()

    def stopped_hosts(self) -> set[str]:
        with self._lock:
            return set(self._stopped)

    def __call__(self, url: str) -> str | None:
        try:
            check_url(url)
        except PhotoRefused as exc:
            self._refuse(url, exc)
            return None
        path = self._cache_path(url)
        if path is not None:
            try:
                data = path.read_bytes()
            except OSError:
                data = None
            if data:
                with self._lock:
                    self.cache_hits += 1
                return base64.b64encode(data).decode()
        host = urlparse(url).netloc.lower()
        with self._lock:
            if host in self._stopped:
                return None
        try:
            self.wait(host)
            req = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
            data = self._opener(req, self.timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in BLOCK_STATUSES:
                with self._lock:
                    first = host not in self._stopped
                    self._stopped.add(host)
                if first:
                    logger.warning(
                        "photo host %s answered HTTP %s: no more photo downloads from it this run",
                        host,
                        exc.code,
                    )
            return None
        except PhotoRefused as exc:
            self._refuse(url, exc)
            return None
        except Exception:  # noqa: BLE001 - a missing photo must not stop text-only tagging
            return None
        with self._lock:
            self.downloads += 1
        if path is not None and data:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
                tmp.write_bytes(data)
                tmp.replace(path)
            except OSError as exc:
                logger.debug("photo cache write failed: %s", exc)
        return base64.b64encode(data).decode()
