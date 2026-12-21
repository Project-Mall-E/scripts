"""Tests for storage.supabase_provider (mocked Supabase client)."""

from dataclasses import dataclass
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from get_store_url_and_tags.models import Product
from get_store_url_and_tags.storage.supabase_provider import SupabaseStorageProvider


def test_supabase_upsert_no_item_link_raises() -> None:
    @dataclass
    class BadItem:
        name: str

    bad = BadItem(name="x")
    with patch.object(SupabaseStorageProvider, "_ensure_client"):
        provider = SupabaseStorageProvider(url="https://fake.supabase.co", key="fake-key")
        provider._client = None
        with patch(
            "get_store_url_and_tags.storage.supabase_provider.item_to_dict", return_value={}
        ):
            with pytest.raises(ValueError, match="item_link"):
                provider.upsert(bad)


def test_supabase_upsert_calls_rpc(sample_product: Product) -> None:
    mock_rpc = MagicMock()
    mock_execute = MagicMock()
    mock_rpc.return_value.execute = mock_execute

    mock_client = MagicMock()
    mock_client.rpc = mock_rpc

    with patch.object(SupabaseStorageProvider, "_ensure_client"):
        provider = SupabaseStorageProvider(url="https://fake.supabase.co", key="fake-key")
        provider._client = mock_client

        provider.upsert(sample_product)

        mock_rpc.assert_called_once()
        assert mock_rpc.call_args[0][0] == "upsert_product_from_json"
        call_payload = mock_rpc.call_args[0][1]
        assert call_payload["p"]["item_link"] == sample_product.item_link
        assert call_payload["p"]["store"] == sample_product.store
        assert call_payload["p"]["tags"] == sample_product.tags
        assert call_payload["p"]["item_image_links"] == sample_product.item_image_links
        assert call_payload["p"]["item_descriptions"] == sample_product.item_descriptions
        mock_execute.assert_called_once()


def test_supabase_get_by_url_found(sample_product: Product) -> None:
    mock_execute = MagicMock()
    mock_execute.return_value = MagicMock(
        data=[{"item_link": sample_product.item_link, "item_name": sample_product.item_name}]
    )
    mock_limit = MagicMock()
    mock_limit.execute = mock_execute
    mock_eq = MagicMock()
    mock_eq.limit.return_value = mock_limit
    mock_select = MagicMock()
    mock_select.eq.return_value = mock_eq
    mock_from = MagicMock()
    # Provider calls: client.from_("products_with_tags").select("*")...
    # So we must stub on the callable's return_value.
    mock_from.return_value.select.return_value = mock_select

    mock_client = MagicMock()
    mock_client.from_ = mock_from

    with patch.object(SupabaseStorageProvider, "_ensure_client"):
        provider = SupabaseStorageProvider(url="https://fake.supabase.co", key="fake-key")
        provider._client = mock_client

        result = provider.get_by_url(sample_product.item_link)

        assert result is not None
        assert result["item_link"] == sample_product.item_link
        mock_from.assert_called_once_with("products_with_tags")
        mock_from.return_value.select.assert_called_once_with("*")
        mock_eq.limit.assert_called_once_with(1)


def test_supabase_get_by_url_not_found() -> None:
    mock_execute = MagicMock()
    mock_execute.return_value = MagicMock(data=[])
    mock_limit = MagicMock()
    mock_limit.execute = mock_execute
    mock_eq = MagicMock()
    mock_eq.limit.return_value = mock_limit
    mock_select = MagicMock()
    mock_select.eq.return_value = mock_eq
    mock_from = MagicMock()
    # Provider calls: client.from_("products_with_tags").select("*")...
    # So we must stub on the callable's return_value.
    mock_from.return_value.select.return_value = mock_select

    mock_client = MagicMock()
    mock_client.from_ = mock_from

    with patch.object(SupabaseStorageProvider, "_ensure_client"):
        provider = SupabaseStorageProvider(url="https://fake.supabase.co", key="fake-key")
        provider._client = mock_client

        assert provider.get_by_url("https://example.com/missing") is None


def test_supabase_delete_stale_items_all_stores() -> None:
    chain = MagicMock()
    chain.lt.return_value = chain
    chain.select.return_value = chain
    chain.execute.return_value = MagicMock(data=[{"id": 1}, {"id": 2}])

    table_ret = MagicMock()
    table_ret.delete.return_value = chain

    mock_client = MagicMock()
    mock_client.table.return_value = table_ret

    cutoff = datetime(2025, 1, 1, tzinfo=UTC)
    with patch.object(SupabaseStorageProvider, "_ensure_client"):
        provider = SupabaseStorageProvider(url="https://fake.supabase.co", key="fake-key")
        provider._client = mock_client

        n = provider.delete_items_not_updated_since(cutoff, store_names=None)

    assert n == 2
    mock_client.table.assert_called_once_with("products")
    chain.lt.assert_called_once_with("updated_at", "2025-01-01T00:00:00Z")
    chain.select.assert_not_called()
    chain.in_.assert_not_called()


def test_supabase_delete_stale_items_scoped_stores() -> None:
    chain = MagicMock()
    chain.lt.return_value = chain
    chain.in_.return_value = chain
    chain.select.return_value = chain
    chain.execute.return_value = MagicMock(data=[{"id": 1}])

    table_ret = MagicMock()
    table_ret.delete.return_value = chain

    mock_client = MagicMock()
    mock_client.table.return_value = table_ret

    cutoff = datetime(2025, 6, 15, 12, 30, tzinfo=UTC)
    with patch.object(SupabaseStorageProvider, "_ensure_client"):
        provider = SupabaseStorageProvider(url="https://fake.supabase.co", key="fake-key")
        provider._client = mock_client

        n = provider.delete_items_not_updated_since(cutoff, store_names=["A", "B"])

    assert n == 1
    chain.in_.assert_called_once_with("store", ["A", "B"])


def test_supabase_upsert_sends_every_category_page() -> None:
    categories = [
        {"url": "https://a.com/mens/tops", "tags": ["Mens", "Tops"]},
        {"url": "https://a.com/sale", "tags": ["Sale"]},
        {"url": "https://a.com/new", "tags": ["New Arrivals"]},
    ]
    product = Product(
        store="A",
        item_name="Hoodie",
        item_image_links=[],
        item_link="https://a.com/p/1",
        price="$10",
        tags=["Mens", "Tops", "Sale", "New Arrivals"],
        categories=categories,
    )
    mock_client = MagicMock()
    with patch.object(SupabaseStorageProvider, "_ensure_client"):
        provider = SupabaseStorageProvider(url="https://fake.supabase.co", key="fake-key")
        provider._client = mock_client
        provider.upsert(product)
    name, args = mock_client.rpc.call_args.args
    assert name == "upsert_product_from_json"
    assert args["p"]["categories"] == categories


def test_supabase_get_pdp_fetched_at_chunks_and_maps_rows() -> None:
    calls = []

    def fake_in(column, values):
        calls.append(list(values))
        rows = [{"item_link": v, "pdp_fetched_at": "2026-12-01T00:00:00+00:00"} for v in values[:1]]
        builder = MagicMock()
        builder.execute.return_value.data = rows
        return builder

    client = MagicMock()
    client.from_.return_value.select.return_value.in_.side_effect = fake_in
    provider = SupabaseStorageProvider(url="http://x", key="k")
    provider._client = client
    urls = [f"https://s.com/p{i}" for i in range(250)]
    found = provider.get_pdp_fetched_at(urls)
    assert [len(c) for c in calls] == [100, 100, 50]
    assert found == {"https://s.com/p0": "2026-12-01T00:00:00+00:00",
                     "https://s.com/p100": "2026-12-01T00:00:00+00:00",
                     "https://s.com/p200": "2026-12-01T00:00:00+00:00"}
    client.from_.assert_called_with("products")


def test_base_provider_default_treats_every_product_as_new() -> None:
    from get_store_url_and_tags.storage.base import StorageProvider

    class Minimal(StorageProvider):
        def upsert(self, item): ...
        def get_by_url(self, url): ...

    assert Minimal().get_pdp_fetched_at(["https://s.com/p"]) == {}


def test_supabase_hidden_product_counts_reads_the_rpc() -> None:
    mock_client = MagicMock()
    mock_client.rpc.return_value.execute.return_value = MagicMock(
        data=[{"store": "Alpha", "hidden": 90}, {"store": "Beta", "hidden": 2}]
    )
    with patch.object(SupabaseStorageProvider, "_ensure_client"):
        provider = SupabaseStorageProvider(url="https://fake.supabase.co", key="fake-key")
        provider._client = mock_client

        counts = provider.hidden_product_counts()

    assert counts == {"Alpha": 90, "Beta": 2}
    mock_client.rpc.assert_called_once_with("hidden_product_counts", {})


def test_supabase_hidden_product_counts_empty() -> None:
    mock_client = MagicMock()
    mock_client.rpc.return_value.execute.return_value = MagicMock(data=[])
    with patch.object(SupabaseStorageProvider, "_ensure_client"):
        provider = SupabaseStorageProvider(url="https://fake.supabase.co", key="fake-key")
        provider._client = mock_client

        assert provider.hidden_product_counts() == {}


def _batch_provider(client: MagicMock, batch_size: int = 200) -> SupabaseStorageProvider:
    provider = SupabaseStorageProvider(url="https://fake.supabase.co", key="k", batch_size=batch_size)
    provider._client = client
    return provider


def _items(n: int) -> list[dict]:
    return [{"item_link": f"https://x/{i}", "item_name": f"Item {i}"} for i in range(n)]


def test_supabase_upsert_many_sends_450_products_in_three_calls() -> None:
    client = MagicMock()
    failed = _batch_provider(client).upsert_many(_items(450))
    assert failed == 0
    calls = client.rpc.call_args_list
    assert [c[0][0] for c in calls] == ["upsert_products_from_json"] * 3
    sizes = [len(c[0][1]["p"]) for c in calls]
    assert sizes == [200, 200, 50]
    assert calls[2][0][1]["p"][0]["item_link"] == "https://x/400"


def test_supabase_upsert_many_failed_batch_falls_back_to_single_calls() -> None:
    client = MagicMock()

    def rpc(name, payload):
        res = MagicMock()
        if name == "upsert_products_from_json":
            res.execute.side_effect = RuntimeError("batch boom")
        elif payload["p"]["item_link"] == "https://x/1":
            res.execute.side_effect = RuntimeError("bad product")
        return res

    client.rpc.side_effect = rpc
    failed = _batch_provider(client, batch_size=3).upsert_many(_items(5))
    names = [c[0][0] for c in client.rpc.call_args_list]
    # batch of 3 fails -> 3 single calls; batch of 2 fails -> 2 single calls
    assert names.count("upsert_products_from_json") == 2
    assert names.count("upsert_product_from_json") == 5
    assert failed == 1


def test_supabase_upsert_many_skips_item_without_link() -> None:
    client = MagicMock()
    failed = _batch_provider(client).upsert_many([{"name": "no link"}, *_items(2)])
    assert failed == 1
    assert len(client.rpc.call_args[0][1]["p"]) == 2


def test_supabase_upsert_many_empty_makes_no_calls() -> None:
    client = MagicMock()
    assert _batch_provider(client).upsert_many([]) == 0
    client.rpc.assert_not_called()


def test_supabase_batch_size_from_env(monkeypatch) -> None:
    monkeypatch.setenv("SUPABASE_UPSERT_BATCH_SIZE", "7")
    assert SupabaseStorageProvider(url="u", key="k")._batch_size == 7
    monkeypatch.setenv("SUPABASE_UPSERT_BATCH_SIZE", "zero")
    assert SupabaseStorageProvider(url="u", key="k")._batch_size == 200


def test_base_upsert_many_counts_failures_and_continues() -> None:
    from get_store_url_and_tags.storage.base import StorageProvider

    seen: list = []

    class P(StorageProvider):
        def upsert(self, item):
            if item == "bad":
                raise ValueError("x")
            seen.append(item)

        def get_by_url(self, url):
            return None

    assert P().upsert_many(["a", "bad", "b"]) == 1
    assert seen == ["a", "b"]
