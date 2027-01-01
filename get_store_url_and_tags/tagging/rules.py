import re
from urllib.parse import unquote, urlparse

from ..utils.logger import get_logger
from .vocabulary import (
    DRESS_AS_ADJECTIVE,
    FABRIC_JERSEY,
    NOT_A_CHILD,
    SPLIT_SWIMSUIT,
    TAG_VOCABULARY,
)

logger = get_logger(__name__)

NOT_A_CHILD_RE = re.compile(NOT_A_CHILD, re.IGNORECASE)

_DRESS_AS_ADJECTIVE_RE = re.compile(DRESS_AS_ADJECTIVE, re.IGNORECASE)
_SPLIT_SWIMSUIT_RE = re.compile(SPLIT_SWIMSUIT, re.IGNORECASE)
_FABRIC_JERSEY_RE = re.compile(FABRIC_JERSEY, re.IGNORECASE)


class TagExtractor:
    """
    Extracts tags from URLs, page titles, nav text, and breadcrumbs.

    Uses rule-based pattern matching against predefined keyword lists.
    """

    def __init__(self, rules: dict[str, dict[str, list[str]]] | None = None):
        self.rules = rules or TAG_VOCABULARY
        self._compiled_patterns = self._compile_patterns()

    def _compile_patterns(self) -> dict[str, dict[str, re.Pattern]]:
        """Pre-compile regex patterns for performance."""
        compiled: dict[str, dict[str, re.Pattern]] = {}

        for dimension, tags in self.rules.items():
            compiled[dimension] = {}
            for tag_name, keywords in tags.items():
                escaped = [re.escape(kw) for kw in keywords]
                pattern = r"(?:^|[-_/\s])(" + "|".join(escaped) + r")(?:[-_/\s]|$)"
                compiled[dimension][tag_name] = re.compile(pattern, re.IGNORECASE)

        return compiled

    def _normalize_text(self, text: str) -> str:
        """Normalize text for matching."""
        text = unquote(text)
        text = text.lower()
        text = re.sub(r"[^\w\s-]", " ", text)
        text = re.sub(r"\s+", " ", text)
        return text.strip()

    def _extract_url_segments(self, url: str) -> str:
        """Extract searchable text from URL path."""
        parsed = urlparse(url)
        path = parsed.path
        path = re.sub(r"/cat\d+", "", path)
        path = re.sub(r"/clr\w+\d+", "", path)
        path = "/".join(self._drop_combined_parents(path.split("/")))
        # Here, while "/" still separates the folders.
        path = NOT_A_CHILD_RE.sub("", unquote(path))
        folders = (f.replace("-", " ").replace("_", " ") for f in path.split("/"))
        return " | ".join(t for t in (self._normalize_text(f) for f in folders) if t)

    def _drop_combined_parents(self, segments: list[str]) -> list[str]:
        """Drop an "x-and-y" folder when a later folder names only part of it: in
        /shorts-and-skirts/skirts/ the page holds skirts, so it must not get the Shorts tag.
        A folder that also gives another kind of tag (womens-shorts-and-skirts) is kept whole."""

        def matches(segment: str) -> dict[str, set[str]]:
            return self.extract_from_text(segment.replace("-", " "))

        kept = []
        for i, segment in enumerate(segments):
            if "-and-" in segment:
                combined = matches(segment)
                later = [matches(s).get("category", set()) for s in segments[i + 1 :]]
                if set(combined) == {"category"} and any(
                    found and found < combined["category"] for found in later
                ):
                    continue
            kept.append(segment)
        return kept

    def extract_from_text(self, text: str) -> dict[str, set[str]]:
        """
        Extract tags from arbitrary text.

        Args:
            text: Text to search for tag keywords

        Returns:
            Dict mapping dimension names to sets of matched tags
        """
        if not text:
            return {}

        text = NOT_A_CHILD_RE.sub("", text)
        text = text.replace("|", " ")  # a folder border, which only the filter above needs
        text = _DRESS_AS_ADJECTIVE_RE.sub("", text)
        text = _SPLIT_SWIMSUIT_RE.sub("swim", text)
        text = _FABRIC_JERSEY_RE.sub("", text)
        normalized = self._normalize_text(text)
        results: dict[str, set[str]] = {}

        for dimension, patterns in self._compiled_patterns.items():
            matched = set()
            for tag_name, pattern in patterns.items():
                if pattern.search(normalized) or pattern.search(text.lower()):
                    matched.add(tag_name)
            if matched:
                results[dimension] = matched

        return results

    def extract(
        self,
        url: str,
        nav_text: str | None = None,
        page_title: str | None = None,
        breadcrumb_text: str | None = None,
    ) -> list[str]:
        """
        Extract tags from all available sources.

        Priority: URL path > nav text > page title > breadcrumbs

        Args:
            url: The category URL
            nav_text: Text from the navigation link
            page_title: The page's <title> tag content
            breadcrumb_text: Breadcrumb trail text

        Returns:
            List of extracted tag names (not yet normalized)
        """
        all_matches: dict[str, set[str]] = {
            "gender": set(),
            "category": set(),
            "occasion": set(),
        }

        sources = [
            ("url", self._extract_url_segments(url)),
            ("nav_text", nav_text),
            ("page_title", page_title),
            ("breadcrumbs", breadcrumb_text),
        ]

        for _source_name, text in sources:
            if not text:
                continue

            matches = self.extract_from_text(text)

            for dimension, tags in matches.items():
                if dimension not in all_matches:
                    all_matches[dimension] = set()
                all_matches[dimension].update(tags)

        if "Kids" not in all_matches["gender"]:
            all_matches.pop("section", None)

        result = []
        for dimension in ["gender", "section", "category", "occasion"]:
            tags = all_matches.get(dimension, set())
            result.extend(sorted(tags))

        logger.debug("Extracted tags from %s: %s", url, result)
        return result
