"""American Eagle product listing scraper."""

from bs4 import BeautifulSoup

from ..base import BaseScraper
from ..card_descriptions import (
    collect_item_descriptions_from_card,
    merge_unique_word_lists,
    unique_words_from_texts,
)
from ..parsing import collect_image_urls, first_match, parse_price
from ..product import Product

STORE_NAME = "AmericanEagle"

# Strip from title tokenization only; listing tiles often have no color/fit nodes.
_AE_TITLE_NOISE_WORDS: frozenset[str] = frozenset({"ae", "aerie"})


def _american_eagle_item_descriptions(card, name: str) -> list[str]:
    """
    UGP listing tiles use data-testid (not data-qa) and often omit swatches; merge
    global card hints with tokenized product title + merchant badges.
    """
    dom_words = collect_item_descriptions_from_card(card, name)
    name_words = [w for w in unique_words_from_texts([name]) if w not in _AE_TITLE_NOISE_WORDS]
    return merge_unique_word_lists(dom_words, name_words)


class AmericanEagleScraper(BaseScraper):
    def __init__(self):
        super().__init__(STORE_NAME)
        self.base_url = "https://www.ae.com"

    def parse_html(self, soup: BeautifulSoup, tags: list[str]) -> list[Product]:
        products = []
        cards = soup.find_all("div", attrs={"data-qa": "product-card"})
        if not cards:
            cards = soup.find_all("div", class_=lambda c: c and "product-tile" in c.lower())

        for card in cards:
            name_elem = first_match(card, ["h3", "h2", 'div[class*="name" i]'])

            price_elem = first_match(
                card,
                [
                    'div[data-qa="price"]',
                    '[data-testid="sale-price"]',
                    '[data-testid="list-price"]',
                    'span[class*="price" i]',
                    'div[class*="price" i]',
                ],
            )

            link_elem = card.find("a")

            name = name_elem.text.strip() if name_elem else None
            price = price_elem.text.strip() if price_elem else None

            link = link_elem["href"] if link_elem and link_elem.has_attr("href") else None
            item_image_links = collect_image_urls(card, self.base_url, attrs=("src",))

            if link and link.startswith("/"):
                link = self.base_url + link

            if name:
                parsed = parse_price(price)
                item_descriptions = _american_eagle_item_descriptions(card, name)
                products.append(
                    Product(
                        store=self.store_name,
                        item_name=name,
                        item_image_links=item_image_links,
                        item_link=link,
                        price=price,
                        price_amount=parsed.current,
                        original_price_amount=parsed.original,
                        currency=parsed.currency,
                        tags=tags,
                        item_descriptions=item_descriptions,
                    )
                )
        return products
