"""An American Eagle product under two menu paths is one product, in a run and over runs."""

from unittest.mock import MagicMock

import pytest

from get_store_url_and_tags.models import Product
from get_store_url_and_tags.scraping.orchestrator import merge_duplicate_products
from get_store_url_and_tags.storage.supabase_provider import SupabaseStorageProvider
from get_store_url_and_tags.utils.product_key import product_key

BASE = "https://www.ae.com/us/en/p/"
TAIL = "aeo-mens-stretch-cotton-boxer-short/0220_0031_615"
UNDERWEAR = f"{BASE}men/loungewear-pjs/underwear/{TAIL}"
NEW_IN = f"{BASE}men/new-this-week/{TAIL}"
OTHER_COLOUR = f"{BASE}men/new-this-week/aeo-mens-stretch-cotton-boxer-short/0220_3819_005"


def _product(link: str, tag: str, store: str = "AmericanEagle") -> Product:
    return Product(
        store=store,
        item_name="Boxer Short",
        item_image_links=[],
        item_link=link,
        price="$9.57",
        tags=[tag],
        item_descriptions=[],
        categories=[{"url": f"https://www.ae.com/c/{tag}", "tags": [tag]}],
    )


class _Query:
    """The part of a PostgREST query the provider uses, over a list of rows."""

    def __init__(self, rows):
        self.rows = rows

    def select(self, *_):
        return self

    def order(self, column):
        return _Query(sorted(self.rows, key=lambda r: r[column]))

    def eq(self, column, value):
        return _Query([r for r in self.rows if r[column] == value])

    def gt(self, column, value):
        return _Query([r for r in self.rows if r[column] > value])

    def in_(self, column, values):
        return _Query([r for r in self.rows if r[column] in values])

    def limit(self, count):
        return _Query(self.rows[:count])

    def execute(self):
        # The server has its own row limit, below what is asked for.
        return MagicMock(data=self.rows[:2])


def _row(row_id: int, link: str, pdp: str | None = None, store: str = "AmericanEagle") -> dict:
    return {"id": row_id, "item_link": link, "store": store, "pdp_fetched_at": pdp}


def _provider(rows: list[dict]) -> SupabaseStorageProvider:
    provider = SupabaseStorageProvider(url="https://fake.supabase.co", key="fake-key")
    provider._client = MagicMock()
    provider._client.from_.side_effect = lambda _table: _Query(rows)
    return provider


def _sent(provider: SupabaseStorageProvider) -> list[str]:
    return [row["item_link"] for row in provider._client.rpc.call_args[0][1]["p"]]


def test_two_menu_paths_in_a_run_give_one_product_with_both_tags() -> None:
    merged, duplicates = merge_duplicate_products(
        [_product(UNDERWEAR, "Underwear"), _product(NEW_IN, "New")]
    )
    assert duplicates == 1
    (product,) = merged
    assert product.item_link == UNDERWEAR
    assert product.tags == ["Underwear", "New"]
    assert [c["tags"] for c in product.categories] == [["Underwear"], ["New"]]


def test_another_colour_stays_a_separate_product() -> None:
    merged, _ = merge_duplicate_products([_product(NEW_IN, "New"), _product(OTHER_COLOUR, "New")])
    assert len(merged) == 2


@pytest.mark.parametrize(
    ("store", "link"),
    [
        ("Gap", UNDERWEAR),
        ("AmericanEagle", "https://www.ae.com/us/en/p/polo"),
        ("AmericanEagle", f"https://example.com/p/{TAIL}"),
        # A refused http address must not take the place of the https one in a merge.
        ("AmericanEagle", UNDERWEAR.replace("https:", "http:")),
        ("AmericanEagle", None),
    ],
)
def test_no_product_key(store: str, link: str | None) -> None:
    assert product_key(store, link) is None


def test_a_later_run_saves_under_the_stored_address() -> None:
    filler = [_row(n, f"{BASE}a/b/{n}_{n}_{n}") for n in range(1, 4)]
    provider = _provider([*filler, _row(10, UNDERWEAR)])
    assert provider.upsert_many([_product(NEW_IN, "New"), _product(OTHER_COLOUR, "New")]) == 0
    assert _sent(provider) == [UNDERWEAR, OTHER_COLOUR]


def test_of_two_stored_rows_the_older_one_is_updated() -> None:
    provider = _provider([_row(20, NEW_IN), _row(10, UNDERWEAR)])
    provider.upsert(_product(NEW_IN, "New"))
    assert provider._client.rpc.call_args[0][1]["p"]["item_link"] == UNDERWEAR


def test_stored_addresses_are_read_once_and_only_for_keyed_stores() -> None:
    provider = _provider([_row(10, UNDERWEAR)])
    provider.upsert_many([_product("https://www.gap.com/p/1", "New", store="Gap")])
    provider._client.from_.assert_not_called()
    provider.upsert_many([_product(NEW_IN, "New")])
    reads = provider._client.from_.call_count
    provider.upsert_many([_product(NEW_IN, "New")])
    assert provider._client.from_.call_count == reads


def test_a_failed_read_of_the_stored_addresses_saves_nothing() -> None:
    provider = _provider([])
    provider._client.from_.side_effect = ConnectionError("down")
    with pytest.raises(ConnectionError):
        provider.upsert_many([_product(NEW_IN, "New")])
    provider._client.rpc.assert_not_called()


def test_product_page_time_is_found_for_another_menu_path() -> None:
    provider = _provider([_row(10, UNDERWEAR, pdp="2026-12-01T00:00:00Z")])
    assert provider.get_pdp_fetched_at([NEW_IN]) == {NEW_IN: "2026-12-01T00:00:00Z"}
