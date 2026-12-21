"""Saved discovery results: the URLs (with the text the tags come from) found for each store."""

import json
import os
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..models import DiscoveredURL
from ..utils.logger import get_logger

logger = get_logger(__name__)

CACHE_FILE_NAME = "discovery_cache.json"


class DiscoveryCache:
    """One JSON file with the last good URL list of each store and the time it was found.

    An entry also keeps the store's homepage and strategy, so a changed store config is
    never served an old list. The file is replaced in one step, so a crash cannot leave half of it.
    """

    def __init__(self, path: Path, max_age_days: float, refresh: bool = False):
        self.path = Path(path)
        self.max_age_days = max_age_days
        self.refresh = refresh  # --refresh-discovery: never serve a saved list
        self._data: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            logger.warning("Discovery cache %s is unreadable, ignoring it: %s", self.path, e)
            return {}
        stores = data.get("stores") if isinstance(data, dict) else None
        return stores if isinstance(stores, dict) else {}

    def get(
        self, store: str, homepage: str, strategy: str, now: datetime | None = None
    ) -> list[DiscoveredURL] | None:
        """The saved list when it is younger than max_age_days and matches the store config."""
        if self.refresh or self.max_age_days <= 0:
            return None
        entry = self._data.get(store)
        if not isinstance(entry, dict):
            return None
        if entry.get("homepage") != homepage or entry.get("strategy") != strategy:
            return None
        try:
            found_at = datetime.fromisoformat(str(entry["found_at"]))
            if found_at.tzinfo is None:
                found_at = found_at.replace(tzinfo=UTC)
            urls = [DiscoveredURL(**u) for u in entry["urls"]]
        except (KeyError, TypeError, ValueError):
            return None
        if (now or datetime.now(UTC)) - found_at > timedelta(days=self.max_age_days):
            return None
        return urls or None

    def has_entry(self, store: str) -> bool:
        return isinstance(self._data.get(store), dict)

    def put(
        self,
        store: str,
        homepage: str,
        strategy: str,
        urls: list[DiscoveredURL],
        now: datetime | None = None,
    ) -> None:
        """Save a list that found URLs. An empty list never replaces a saved one."""
        if not urls:
            return
        self._data[store] = {
            "found_at": (now or datetime.now(UTC)).isoformat(),
            "homepage": homepage,
            "strategy": strategy,
            "urls": [asdict(u) for u in urls],
        }
        self._write()

    def _write(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps({"stores": self._data}, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            logger.error("Could not save the discovery cache %s: %s", self.path, e)
