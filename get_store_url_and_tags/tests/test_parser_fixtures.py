"""Every registered parser parses its saved HTML fixture offline (no network, no browser)."""

from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from get_store_url_and_tags.fixtures import store_slug
from get_store_url_and_tags.scraping.base import SCRAPER_REGISTRY
from get_store_url_and_tags.scraping.scrapers import get_scraper_for_store

FIXTURES = Path(__file__).parent / "fixtures"

# store -> (fixture file, product count, one known product: name, price, link)
EXPECTED = {
    "Altar'dState": (
        "as-new-arrivals.html",
        26,
        (
            "Laney Boucle Mini Skort",
            "$64.00",
            "https://www.altardstate.com/as/clothing/bottoms/skirts-skorts/laney-boucle-mini-skort/A5907B-K477-1-1238.html",
        ),
    ),
    "AmericanEagle": (
        "tops-cat10025.html",
        30,
        (
            "AE Relaxed Fit Long-Sleeve Sport T-Shirt",
            "$49.95 $30.00",
            "https://www.ae.com/us/en/p/men/tops/t-shirts/ae-relaxed-fit-long-sleeve-sport-t-shirt/2171_5524_100",
        ),
    ),
    "AloYoga": (
        "womens-leggings.html",
        15,
        (
            "Airlift High-Waist 7/8 Lotus Legging - Dark Ruby",
            "158 USD",
            "https://www.aloyoga.com/products/w54237r-airlift-high-waist-7-8-lotus-legging-dark-ruby",
        ),
    ),
    "Birkenstock": (
        "mens-shoes.html",
        24,
        (
            "Arizona Shearling Suede Leather Black",
            "$164.95 $123.71",
            "https://www.birkenstock.com/us/arizona-shearling-suede-leather/arizona-shearling-suedeleather-0-eva-u_49.html",
        ),
    ),
    "BrandyMelville": (
        "collections-just-in.html",
        20,
        (
            "Avery Top",
            "$24",
            "https://us.brandymelville.com/products/avery-top-2",
        ),
    ),
    "Hollister": (
        "womens-listing.html",
        90,
        (
            "Eyelash Cardigan",
            "$49.95 $37.46",
            "https://www.hollisterco.com/shop/us/p/eyelash-cardigan-64137344?seq=03",
        ),
    ),
    "Saucony": (
        "womens-shoes.html",
        7,
        (
            "Women's Endorphin Speed 6",
            "$180.00",
            "https://www.saucony.com/en/endorphin-speed-6/62368W.html",
        ),
    ),
    "MackWeldon": (
        "t-shirts.html",
        11,
        (
            "SILVER Crew Neck T-Shirt",
            "$58",
            "https://mackweldon.com/products/silver-crew-neck-t-shirt",
        ),
    ),
    "PsychoBunny": (
        "polos-last-page.html",
        15,
        (
            "Men's lenny interlock polo",
            "$118.00",
            "https://www.psychobunny.com/products/mens-lenny-interlock-polo-mt0100280-049-ecru",
        ),
    ),
    "JohnnieO": (
        "mens-polos-last-page.html",
        50,
        (
            "Performance Jersey Polo - Pop Tails",
            "$105",
            "https://www.johnnie-o.com/products/jmpo103320_26fa_navy_pop-tails",
        ),
    ),
    "KendraScott": (
        "jewelry-rings.html",
        24,
        (
            "Tatum June Band Ring",
            "$65",
            "https://www.kendrascott.com/jewelry/rings/tatum-june-band-ring%C2%A0/196088905495.html",
        ),
    ),
    "BuckMason": (
        "womens-denim.html",
        15,
        ("Jet Set Jean", "$208", "https://www.buckmason.com/products/d046-jet-set-jean"),
    ),
    "Chubbies": (
        "short-sleeve-shirts.html",
        20,
        (
            "Resort Weave Friday Shirt - The Great Grand Poppy",
            "$64.50",
            "https://www.chubbiesshorts.com/products/the-great-grand-poppy-resort-weave-friday-shirt",
        ),
    ),
    "UNTUCKit": (
        "polos.html",
        19,
        (
            "Classic Cotton Pique Long-Sleeve Polo",
            "$79.50",
            "https://www.untuckit.com/products/wadsworth-navy-blazer",
        ),
    ),
    "Bonobos": (
        "casual-shirts.html",
        6,
        (
            "Waffle Button Down Shirt",
            "$89 $70",
            "https://bonobos.com/products/waffle-button-down-shirt-forest-green-0",
        ),
    ),
    "SteveMadden": (
        "womens-booties.html",
        6,
        (
            "Morals Wheat Nubuck",
            "$169.95 $129.97",
            "https://www.stevemadden.com/products/morals-wheat-nubuck",
        ),
    ),
    "DolceVita": (
        "shoes-sneakers.html",
        6,
        (
            "Merit Velcro Sneakers White Gold Leather",
            "$139 $89.90",
            "https://www.dolcevita.com/products/merit-velcro-sneakers-white-gold-leather",
        ),
    ),
    "DrMartens": (
        "womens-boots.html",
        9,
        (
            "Jadon III Boot Pisa Leather Platforms",
            "$210.00",
            "https://www.drmartens.com/us/en/jadon-pisa-leather-platform-boots-black/p/26378001",
        ),
    ),
    "Edikted": (
        "collections-tops.html",
        96,
        (
            "Moni Tie Front Long Sleeve Top",
            "$58.00 $29.00",
            "https://edikted.com/products/s27219_black",
        ),
    ),
    "Garage": (
        "tops-tank-tops.html",
        36,
        (
            "Plunge Halter Mesh Corset Top",
            "$59.95 $24.50",
            "https://www.garageclothing.com/us/p/plunge-halter-mesh-corset-top/1001013968NC.html",
        ),
    ),
    "Gymshark": (
        "leggings-womens.html",
        60,
        (
            "Vital Regular Leggings",
            "$54 $27",
            "https://www.gymshark.com/products/gymshark-vital-seamless-2-0-leggings-vintage-pink-marl-ss24",
        ),
    ),
    "Vuori": (
        "womens-pants-sale.html",
        48,
        (
            "Waffle Wideleg Pant",
            "$118 $94",
            "https://vuoriclothing.com/products/womens-waffle-wideleg-pant-maraschino",
        ),
    ),
    "Skims": (
        "slip-dresses.html",
        22,
        (
            "WAFFLE henley dress",
            "$108 $64",
            "https://skims.com/products/waffle-henley-dress-snow-deer-ornament-print",
        ),
    ),
    "Express": (
        "sweaters-cat2012.html",
        49,
        (
            "Cotton Embroidered Bow Relaxed V-Neck Sweater",
            "$78.00 $54.60",
            "https://www.express.com/clothing/women/cotton-embroidered-bow-relaxed-v-neck-sweater/pro/08260336",
        ),
    ),
    "JCrew": (
        "clothing-sweaters.html",
        17,
        (
            "Tiny Rollneck™",
            "$98 $62.99",
            "https://www.jcrew.com/m/womens/categories/clothing/sweaters/rollneck/MQ315?colorProductCode=CX627",
        ),
    ),
    "Nike": (
        "womens-vests.html",
        20,
        (
            "Nike Sportswear Chill Knit Women's Loose Sweater Vest",
            "$65 $42.97",
            "https://www.nike.com/t/sportswear-chill-knit-womens-loose-sweater-vest-wGkXJuHV/IM5522-608",
        ),
    ),
    "Gap": (
        "men-shorts.html",
        12,
        (
            '7" Relaxed Shorts',
            "$49.95 $39.99",
            "https://www.gap.com/browse/product.do?pid=889839022",
        ),
    ),
    "OldNavy": (
        "women-pajamas-1.html",
        12,
        (
            "Sunday Sleep Knit Jersey Pant Set for Women",
            "$49.99 $39.99",
            "https://oldnavy.gap.com/browse/product.do?pid=422082502",
        ),
    ),
    "BananaRepublic": (
        "men-blazers.html",
        12,
        (
            "TAILORED SLIM ITALIAN BARATHA SUIT JACKET",
            "$448.00",
            "https://bananarepublic.gap.com/browse/product.do?pid=906743002",
        ),
    ),
    "Carhartt": (
        "c-outerwear.html",
        24,
        (
            "Iconic J140 Firm Duck Active Jac",
            "$129.99 — $139.99",
            "https://www.carhartt.com/product/106673/iconic-j140-firm-duck-active-jac",
        ),
    ),
    "PrincessPolly": (
        "collections-new.html",
        6,
        (
            "Kolumbia Low Rise Jort Leopard",
            "$69.00",
            "https://us.princesspolly.com/products/kolumbia-low-rise-jort-leopard",
        ),
    ),
    "Abercrombie": (
        "handmade-listing.html",
        3,
        (
            "Wide Leg Jean",
            "$89.00",
            "https://www.abercrombie.com/shop/us/p/wide-leg-jean-222",
        ),
    ),
    "Puma": (
        "platform-shoes.html",
        34,
        (
            "Palermo Moda Women's Sneakers",
            "$95.00 $57.99",
            "https://us.puma.com/us/en/pd/palermo-moda-sneakers-women/397727",
        ),
    ),
    "On": (
        "shoes-womens.html",
        9,
        (
            "Cloud X 5, Women – Training",
            "$160.00",
            "https://www.on.com/en-us/products/cloud-x-w-3wg3006/womens/pearl-oyster-shoes-3WG30066221",
        ),
    ),
}


def _parse(store: str, file_name: str):
    html = (FIXTURES / store_slug(store) / file_name).read_text(encoding="utf-8")
    scraper = get_scraper_for_store(store)
    return scraper.parse_html(BeautifulSoup(html, "html.parser"), ["Test", "Tag"])


def test_every_registered_parser_has_a_fixture_and_expectation() -> None:
    assert set(SCRAPER_REGISTRY) <= set(EXPECTED), "add a fixture and EXPECTED row for new parser"
    for store, (file_name, _, _) in EXPECTED.items():
        assert (FIXTURES / store_slug(store) / file_name).is_file(), store


@pytest.mark.parametrize("store", sorted(EXPECTED))
def test_parser_finds_the_expected_products_in_its_fixture(store: str) -> None:
    file_name, count, (name, price, link) = EXPECTED[store]
    products = _parse(store, file_name)
    assert len(products) == count
    match = [p for p in products if p.item_link == link]
    assert len(match) == 1
    assert match[0].item_name == name
    assert match[0].price == price
    assert match[0].tags == ["Test", "Tag"]


def test_fixtures_hold_no_tracking_scripts() -> None:
    for path in FIXTURES.rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        assert "<script src" not in text, path
