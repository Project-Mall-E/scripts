"""Clean the price text a store gives to screen readers.

Some cards hold a sentence such as "Was $100, now $70" next to the visible prices, or a label
such as "Now:". The app shows the saved price text as it is, so those words are removed here.
"""

import re

_AMOUNT = r"[$€£¥]?\s?\d(?:[\d.,]*\d)?"
_RANGE = rf"{_AMOUNT}(?:\s*(?:-|–|—|to\b)\s*{_AMOUNT})?"
_SENTENCE_RE = re.compile(
    rf"\bwas\b\s*:?\s*(?P<was>{_RANGE})\s*,?\s*\bnow\b\s*:?\s*(?P<now>{_RANGE})", re.IGNORECASE
)
_LABEL_RE = re.compile(r"\b(?:was|now)\b\s*:?\s*(?=[$€£¥])", re.IGNORECASE)
_GLUED_RE = re.compile(r"(?<=\d)(?=[$€£¥])")
_NUMBER_RE = re.compile(r"\d(?:[\d.,]*\d)?")
_MARKED_RE = re.compile(rf"[$€£¥]\s?({_NUMBER_RE.pattern})")


def _numbers(found: list[str]) -> set[float]:
    return {float(n.replace(",", "")) for n in found if n.count(".") <= 1}


def clean_price_text(text: str | None) -> str | None:
    """Return the price text without "Was" and "now". Text without those words is unchanged.

    "Was $100, now $70$100$70" gives "$100 $70": the sentence repeats the visible prices, so it
    is dropped. When the text after the sentence does not hold both amounts, the sentence's own
    amounts are kept ("Was $44.95, now $33.71" gives "$44.95 $33.71"), so no number is lost.
    """
    if not text:
        return text
    cleaned = text
    sentence = _SENTENCE_RE.search(cleaned)
    if sentence:
        was, now = sentence.group("was").strip(), sentence.group("now").strip()
        rest = (cleaned[: sentence.start()] + cleaned[sentence.end() :]).strip()
        said = _numbers(_NUMBER_RE.findall(f"{was} {now}"))
        # Only amounts with a currency sign count: the 50 in "50% off" is not a price.
        cleaned = rest if said <= _numbers(_MARKED_RE.findall(rest)) else f"{was} {now}"
    cleaned = _LABEL_RE.sub("", cleaned)
    if cleaned == text:
        return text
    return " ".join(_GLUED_RE.sub(" ", cleaned).split())
