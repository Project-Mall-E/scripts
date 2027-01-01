"""Declarative scraper base: describe a store's product cards with selectors."""

from typing import ClassVar

from bs4 import BeautifulSoup
from bs4.element import Tag

from ..models import Product
from ..utils.urls import abs_url
from .base import BaseScraper
from .card_descriptions import (
    collect_item_descriptions_from_card,
    merge_unique_word_lists,
    unique_words_from_texts,
)
from .images import DEFAULT_ATTRS, collect_image_urls
from .parsing import first_match, parse_price


class CardScraper(BaseScraper):
    """Parse a listing page from class attributes; override one `extract_*` hook per field.

    Class attributes (CSS selectors are tried in order, the first match wins):
      STORE_NAME             must match "name" in config/stores.json; registers the scraper
      BASE_URL               resolves relative links and image URLs
      card_selectors         one product card; the first selector that finds any card is used
      name_selectors         name inside a card
      price_selectors        price inside a card
      link_selectors         element with the product href inside a card
      ready_selector         wait for this selector before reading the page (JS-rendered
                             grids); served by the content_ready_selector() method
      image_attrs            <img> attributes to read
      image_keep             optional rule: an image URL is kept only when image_keep(url) is true
      title_noise_words      words left out when the title's words are added to item descriptions

    A card with no name is skipped. Cards with no price or link are dropped later by
    BaseScraper.scrape, which applies the completeness rule.
    """

    card_selectors: ClassVar[list[str]] = []
    name_selectors: ClassVar[list[str]] = ["h3", "h2"]
    price_selectors: ClassVar[list[str]] = []
    link_selectors: ClassVar[list[str]] = ["a"]
    ready_selector: ClassVar[str | None] = None
    image_attrs: ClassVar[tuple[str, ...]] = DEFAULT_ATTRS
    image_keep: ClassVar["staticmethod[[str], bool] | None"] = None
    title_noise_words: ClassVar[frozenset[str]] = frozenset()

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        # A plain function set as `image_keep = fn` would be bound to the instance; keep it as given.
        keep = cls.__dict__.get("image_keep")
        if isinstance(keep, type(lambda: None)):
            cls.image_keep = staticmethod(keep)

    def content_ready_selector(self) -> str | None:
        return self.ready_selector

    def find_cards(self, soup: BeautifulSoup) -> list[Tag]:
        for selector in self.card_selectors:
            cards = soup.select(selector)
            if cards:
                return cards
        return []

    def extract_name(self, card: Tag) -> str | None:
        element = first_match(card, self.name_selectors)
        return (element.get_text(strip=True) or None) if element else None

    def extract_price(self, card: Tag) -> str | None:
        element = first_match(card, self.price_selectors)
        return (element.get_text(strip=True) or None) if element else None

    def extract_link(self, card: Tag) -> str | None:
        element = first_match(card, self.link_selectors)
        href = element.get("href") if element else None
        return abs_url(href, self.base_url) if isinstance(href, str) else None

    def extract_images(self, card: Tag) -> list[str]:
        return collect_image_urls(card, self.base_url, attrs=self.image_attrs, keep=self.image_keep)

    def extract_sizes(self, card: Tag) -> list[dict]:
        """{"label", "in_stock"} per size the card shows (see tagging/sizes.py). Default: none."""
        return []

    def extract_descriptions(self, card: Tag, name: str) -> list[str]:
        words = collect_item_descriptions_from_card(card, name)
        title_words = [
            w for w in unique_words_from_texts([name]) if w not in self.title_noise_words
        ]
        return merge_unique_word_lists(words, title_words)

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        products = []
        for card in self.find_cards(soup):
            name = self.extract_name(card)
            if not name:
                continue
            price = self.extract_price(card)
            parsed = parse_price(price)
            products.append(
                Product(
                    store=self.store_name,
                    item_name=name,
                    item_image_links=self.extract_images(card),
                    item_link=self.extract_link(card),
                    price=price,
                    price_amount=parsed.current,
                    original_price_amount=parsed.original,
                    currency=parsed.currency,
                    tags=tags,
                    item_descriptions=self.extract_descriptions(card, name),
                    sizes=self.extract_sizes(card),
                )
            )
        return products
