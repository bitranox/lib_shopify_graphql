"""Reading variants: their stock at one location, and the product page of each."""

from __future__ import annotations

from typing import Any

import pytest
from shopify_stand_ins import Client, session_on

from lib_shopify_graphql import (
    NoUsableAnswerError,
    VariantListing,
    VariantStock,
    find_variant_listings,
    get_stock_levels,
    iter_variant_listings,
    iter_variant_stock,
)

LOCATION = "gid://shopify/Location/77"


def level(available: int | None) -> dict[str, Any] | None:
    return None if available is None else {"quantities": [{"name": "available", "quantity": available}]}


def variant(number: int, *, sku: str | None = "A", available: int | None = 5, tracked: bool = True) -> dict[str, Any]:
    item = {"id": f"gid://shopify/InventoryItem/{number + 1000}", "tracked": tracked, "inventoryLevel": level(available)}
    return {"id": f"gid://shopify/ProductVariant/{number}", "sku": sku, "inventoryItem": item}


def page(*nodes: dict[str, Any], count: int = 0, following: str | None = None) -> dict[str, Any]:
    position = {"hasNextPage": following is not None, "endCursor": following}
    return {"data": {"productVariantsCount": {"count": count}, "productVariants": {"nodes": list(nodes), "pageInfo": position}}}


def stock(number: int, *, sku: str | None = "A", tracked: bool = True, stocked: bool = True, available: int | None = None) -> VariantStock:
    return VariantStock(
        variant_id=f"gid://shopify/ProductVariant/{number}",
        inventory_item_id=f"gid://shopify/InventoryItem/{number + 1000}",
        sku=sku,
        tracked=tracked,
        stocked=stocked,
        available=available,
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize("location", ["77", LOCATION])
def test_every_variant_comes_with_what_it_holds(location: str) -> None:
    client = Client([page(variant(1), count=3, following="c1"), page(variant(2, available=-4), variant(3, sku=None, available=0), count=3)])
    found = list(iter_variant_stock(session_on(client), location_id=location))
    assert found == [stock(1, available=5), stock(2, available=-4), stock(3, sku=None, available=0)]
    assert [variables for _query, variables, _token in client.sent] == [
        {"first": 100, "after": None, "location": LOCATION},
        {"first": 100, "after": "c1", "location": LOCATION},
    ]


@pytest.mark.os_agnostic
def test_a_variant_without_stock_there_says_so() -> None:
    nameless = variant(3)
    nameless["inventoryItem"]["inventoryLevel"] = {"quantities": [{"name": "on_hand", "quantity": 9}]}
    client = Client([page(variant(1, available=None), variant(2, tracked=False), nameless, count=3)])
    assert list(iter_variant_stock(session_on(client), location_id="77")) == [
        stock(1, stocked=False),
        stock(2, tracked=False, available=5),
        stock(3),
    ]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        ([page(variant(1), count=2)], "1 of 2"),
        ([page(variant(1), count=2, following="c"), page(variant(1), count=2)], "1 of 2"),
        ([page(variant(1), variant(2), count=1)], "2 of 1"),
    ],
)
def test_a_list_that_is_not_whole_ends_in_an_error(answers: list[dict[str, Any] | Exception], reason: str) -> None:
    with pytest.raises(NoUsableAnswerError, match=reason):
        list(iter_variant_stock(session_on(Client(answers)), location_id="77"))


@pytest.mark.os_agnostic
def test_a_shop_without_variants_is_an_empty_list() -> None:
    assert list(iter_variant_stock(session_on(Client([page(count=0)])), location_id="77")) == []


@pytest.mark.os_agnostic
def test_some_levels_are_read_by_item_and_unknown_items_are_missing() -> None:
    nodes = [
        {"id": "gid://shopify/InventoryItem/1", "inventoryLevel": level(4)},
        None,
        {},
        {"id": "gid://shopify/InventoryItem/4", "inventoryLevel": None},
    ]
    client = Client([{"data": {"nodes": nodes}}])
    found = get_stock_levels(session_on(client), ["1", "2", "3", "gid://shopify/InventoryItem/4"], location_id="77")
    assert found == {"gid://shopify/InventoryItem/1": 4}
    ids = [f"gid://shopify/InventoryItem/{number}" for number in (1, 2, 3, 4)]
    assert client.sent[0][1] == {"ids": ids, "location": LOCATION}


@pytest.mark.os_agnostic
def test_more_levels_than_one_query_may_name_are_read_in_parts() -> None:
    client = Client([{"data": {"nodes": []}}, {"data": {"nodes": []}}])
    assert get_stock_levels(session_on(client), [str(number) for number in range(1, 252)], location_id="77") == {}
    assert [len(variables["ids"]) for _query, variables, _token in client.sent] == [250, 1]


def listed(number: int, sku: str | None, url: str | None) -> dict[str, Any]:
    product = {"id": f"gid://shopify/Product/{number}", "handle": f"p{number}", "status": "ACTIVE", "onlineStoreUrl": url}
    return {"id": f"gid://shopify/ProductVariant/{number}", "sku": sku, "product": product}


def listing(number: int, sku: str | None, url: str | None) -> VariantListing:
    return VariantListing(
        variant_id=f"gid://shopify/ProductVariant/{number}",
        sku=sku,
        product_id=f"gid://shopify/Product/{number}",
        handle=f"p{number}",
        status="ACTIVE",
        online_store_url=url,
    )


@pytest.mark.os_agnostic
def test_every_variant_comes_with_its_product_page() -> None:
    client = Client([page(listed(1, "A", "https://shop.example/p1"), following="c"), page(listed(2, None, None))])
    found = list(iter_variant_listings(session_on(client)))
    assert found == [listing(1, "A", "https://shop.example/p1"), listing(2, None, None)]
    assert [variables["after"] for _query, variables, _token in client.sent] == [None, "c"]
    assert client.sent[0][1]["search"] is None


@pytest.mark.os_agnostic
@pytest.mark.parametrize("following", [None, "c"])
def test_a_search_by_sku_says_whether_that_is_all(following: str | None) -> None:
    client = Client([page(listed(1, 'A"\\', None), following=following)])
    found = find_variant_listings(session_on(client), 'A"\\', limit=3)
    assert (found.listings, found.complete) == ((listing(1, 'A"\\', None),), following is None)
    assert client.sent[0][1] == {"first": 3, "after": None, "search": 'sku:"A\\"\\\\"'}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("sku", ["", "  ", "A\nB", "A\x00"])
def test_a_sku_nobody_can_search_for_is_refused(sku: str) -> None:
    client = Client()
    with pytest.raises(ValueError, match="SKU"):
        find_variant_listings(session_on(client), sku)
    assert client.sent == []


@pytest.mark.os_agnostic
def test_a_page_size_shopify_refuses_is_refused_at_once() -> None:
    session = session_on(Client())
    with pytest.raises(ValueError, match="page size"):
        iter_variant_stock(session, location_id="77", page_size=251)
    with pytest.raises(ValueError, match="page size"):
        iter_variant_listings(session, page_size=0)
    with pytest.raises(ValueError, match="page size"):
        find_variant_listings(session, "A", limit=0)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("bad", ["7", "gid://shopify/Product/-1", "gid://shopify/Product/x", "gid://shopify/Product/7\n", ""])
def test_an_id_that_is_none_of_shopifys_makes_the_reply_unusable(bad: str) -> None:
    product = {"id": bad, "handle": "p", "status": "ACTIVE", "onlineStoreUrl": None}
    node = {"id": "gid://shopify/ProductVariant/1", "sku": "A", "product": product}
    answer = {"data": {"productVariants": {"nodes": [node], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
    with pytest.raises(NoUsableAnswerError, match="not the shape"):
        find_variant_listings(session_on(Client([answer])), "A")
