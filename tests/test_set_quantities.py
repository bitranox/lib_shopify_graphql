"""Setting quantities: one answer per item, whatever Shopify or the network does; and the two single writes."""

from __future__ import annotations

import http.client
import urllib.error
from email.message import Message
from typing import TYPE_CHECKING, Any

import pytest
from shopify_stand_ins import THROTTLED, Client, Tokens, app_login, session_on

from lib_shopify_graphql import (
    AuthenticationError,
    GraphQLError,
    GraphQLTimeoutError,
    InventoryReason,
    QuantityOutcome,
    QuantityResult,
    QuantityToSet,
    SessionNotActiveError,
    adjust_inventory,
    logout,
    open_session,
    set_inventory,
    set_inventory_quantities,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from lib_shopify_graphql import ShopifySession

LOCATION = "gid://shopify/Location/77"
DONE: dict[str, Any] = {"data": {"inventorySetQuantities": {"inventoryAdjustmentGroup": {"id": "g"}, "userErrors": []}}}
ONE = QuantityToSet(inventory_item_id="1", quantity=3, change_from=5)
TWO = QuantityToSet(inventory_item_id="gid://shopify/InventoryItem/2", quantity=9, change_from=0)
THREE = QuantityToSet(inventory_item_id="3", quantity=2, change_from=1)
#: As often as a throttled query is asked by default.
TRIES = 6


def item(number: int) -> str:
    return f"gid://shopify/InventoryItem/{number}"


def send(client: Client, *entries: QuantityToSet, session: ShopifySession | None = None, **options: Any) -> tuple[QuantityResult, ...]:
    keys = (f"key-{number}" for number in range(1, 100))
    return set_inventory_quantities(session or session_on(client), entries, location_id="77", new_key=lambda: next(keys), **options)


def outcomes(results: tuple[QuantityResult, ...]) -> list[str]:
    return [each.outcome.value for each in results]


def written(client: Client) -> list[tuple[str, list[str]]]:
    """Each write's key and the items it names."""
    return [
        (variables["key"], [entry["inventoryItemId"] for entry in variables["input"]["quantities"]])
        for _query, variables, _token in client.sent
        if "key" in variables
    ]


def refusal(*errors: tuple[str | None, list[str] | None, str], operation: str = "inventorySetQuantities") -> dict[str, Any]:
    named = [{"code": code, "field": field, "message": message} for code, field, message in errors]
    return {"data": {operation: {"inventoryAdjustmentGroup": None, "userErrors": named}}}


def at(index: int, code: str = "CHANGE_FROM_QUANTITY_STALE") -> tuple[str, list[str], str]:
    return code, ["input", "quantities", str(index), "changeFromQuantity"], f"entry {index}"


def levels(**held: int | None) -> dict[str, Any]:
    nodes = [
        {"id": item(int(name[1:])), "inventoryLevel": None if held_now is None else {"quantities": [{"name": "available", "quantity": held_now}]}}
        for name, held_now in held.items()
    ]
    return {"data": {"nodes": nodes}}


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.invalid", code, "no", Message(), None)


@pytest.mark.os_agnostic
def test_one_write_names_each_quantity_and_the_one_it_replaces() -> None:
    client = Client([DONE])
    regardless = QuantityToSet(inventory_item_id="3", quantity=2, change_from=None)
    assert send(client, ONE, TWO, regardless, reason=InventoryReason.RECEIVED) == tuple(
        QuantityResult(inventory_item_id=item(number), outcome=QuantityOutcome.SET) for number in (1, 2, 3)
    )
    ((query, variables, _token),) = client.sent
    assert "@idempotent(key: $key)" in query
    assert variables == {
        "key": "key-1",
        "input": {
            "name": "available",
            "reason": "received",
            "quantities": [
                {"inventoryItemId": item(1), "locationId": LOCATION, "quantity": 3, "changeFromQuantity": 5},
                {"inventoryItemId": item(2), "locationId": LOCATION, "quantity": 9, "changeFromQuantity": 0},
                {"inventoryItemId": item(3), "locationId": LOCATION, "quantity": 2, "changeFromQuantity": None},
            ],
        },
    }


@pytest.mark.os_agnostic
def test_nothing_to_set_sends_nothing() -> None:
    client = Client()
    assert send(client) == ()
    assert client.sent == []


@pytest.mark.os_agnostic
def test_more_than_one_write_holds_goes_out_in_parts_and_a_failed_part_keeps_the_others() -> None:
    client = Client([DONE, http_error(403)])
    entries = [QuantityToSet(inventory_item_id=str(number), quantity=1, change_from=0) for number in range(1, 252)]
    results = send(client, *entries)
    assert [len(items) for _key, items in written(client)] == [250, 1]
    assert outcomes(results) == ["set"] * 250 + ["not_sent"]
    assert [each.inventory_item_id for each in results] == [item(number) for number in range(1, 252)]


@pytest.mark.os_agnostic
def test_an_item_sold_since_is_left_alone_and_the_others_go_out_again() -> None:
    client = Client([refusal(at(1)), DONE, levels(_2=7)])
    results = send(client, ONE, TWO, THREE)
    assert outcomes(results) == ["set", "stale", "set"]
    assert (results[1].available, results[1].code) == (7, "CHANGE_FROM_QUANTITY_STALE")
    assert written(client) == [("key-1", [item(1), item(2), item(3)]), ("key-2", [item(1), item(3)])]
    assert client.sent[-1][1] == {"ids": [item(2)], "location": LOCATION}


@pytest.mark.os_agnostic
def test_a_stale_item_that_holds_the_wanted_quantity_by_now_is_set() -> None:
    assert outcomes(send(Client([refusal(at(0), at(1)), levels(_1=3, _2=9)]), ONE, TWO)) == ["set", "set"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("read_again", [http_error(503), levels(), levels(_1=None), THROTTLED, {"data": None}])
def test_a_stale_item_that_cannot_be_read_again_is_unclear(read_again: dict[str, Any] | Exception) -> None:
    assert outcomes(send(Client([refusal(at(0)), *[read_again] * TRIES]), ONE)) == ["unclear"]


@pytest.mark.os_agnostic
def test_a_refused_item_keeps_its_reason_and_the_others_go_out_again() -> None:
    client = Client([refusal(at(0, "INVALID_INVENTORY_ITEM")), DONE])
    first, second = send(client, ONE, TWO)
    assert (first.outcome, first.detail, first.code) == (QuantityOutcome.REFUSED, "entry 0", "INVALID_INVENTORY_ITEM")
    assert second.outcome == QuantityOutcome.SET
    assert written(client)[1] == ("key-2", [item(2)])


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "error",
    [("INVALID_REASON", ["input", "reason"], "no such reason"), ("INVALID_INVENTORY_ITEM", ["input", "quantities", "2"], "no such reason")],
    ids=["names no item", "names an item outside the write"],
)
def test_a_refusal_of_the_whole_write_changes_nothing(error: tuple[str, list[str], str]) -> None:
    client = Client([refusal(error)])
    results = send(client, ONE, TWO)
    assert outcomes(results) == ["not_sent", "not_sent"]
    assert {(each.detail, each.code) for each in results} == {("no such reason", error[0])}
    assert len(client.sent) == 1


@pytest.mark.os_agnostic
def test_a_stale_refusal_that_names_no_item_reads_them_all_again() -> None:
    client = Client([refusal(("CHANGE_FROM_QUANTITY_STALE", None, "stale")), levels(_1=4, _2=9)])
    assert outcomes(send(client, ONE, TWO)) == ["stale", "set"]


@pytest.mark.os_agnostic
def test_a_key_still_in_use_leaves_it_open() -> None:
    client = Client([refusal(("IDEMPOTENCY_CONCURRENT_REQUEST", None, "in progress"))])
    assert outcomes(send(client, ONE)) == ["unclear"]


@pytest.mark.os_agnostic
def test_shopify_is_not_asked_without_end() -> None:
    entries = [QuantityToSet(inventory_item_id=str(number), quantity=1, change_from=0) for number in range(1, 13)]
    client = Client([refusal(at(0, "INVALID_INVENTORY_ITEM")) for _round in range(20)])
    results = send(client, *entries)
    # Only of the first round can anybody say that nothing was sent before.
    assert outcomes(results) == ["refused"] + ["unclear"] * 11
    assert [each.detail for each in results[:10]] == ["entry 0"] * 10
    assert len(client.sent) == 10


def late() -> Exception:
    return GraphQLTimeoutError("late", timeout=3.0, query="q")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("failure", [late, lambda: http_error(502), lambda: http_error(408), lambda: http.client.RemoteDisconnected("gone")])
def test_a_lost_answer_is_asked_for_once_more_under_the_same_key(failure: Callable[[], Exception]) -> None:
    client = Client([failure(), DONE])
    assert outcomes(send(client, ONE)) == ["set"]
    assert [key for key, _items in written(client)] == ["key-1", "key-1"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("second", [late(), http_error(403), THROTTLED], ids=["timeout", "403", "throttled"])
def test_an_outcome_once_open_stays_open(second: dict[str, Any] | Exception) -> None:
    assert outcomes(send(Client([late(), *[second] * TRIES]), ONE)) == ["unclear"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "failure",
    [
        http_error(403),
        http_error(429),
        urllib.error.URLError(ConnectionRefusedError("no")),
        {"errors": [{"message": "no", "extensions": {"code": "ACCESS_DENIED"}}]},
    ],
    ids=["403", "429", "connection refused", "access denied"],
)
def test_a_write_shopify_never_began_with_is_not_sent_again(failure: dict[str, Any] | Exception) -> None:
    client = Client([failure])
    assert outcomes(send(client, ONE, TWO)) == ["not_sent", "not_sent"]
    assert len(client.sent) == 1


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "answer",
    [
        {"errors": [{"message": "down", "extensions": {"code": "INTERNAL_SERVER_ERROR"}}]},
        {"errors": [{"message": "no", "extensions": {"code": "ACCESS_DENIED"}}, {"message": "down"}]},
        {"errors": []},
        {"data": None},
        {"data": {"inventorySetQuantities": None}},
        {"data": {"inventorySetQuantities": {"userErrors": "?"}}},
    ],
)
def test_an_answer_that_says_nothing_about_the_write_is_unclear(answer: dict[str, Any]) -> None:
    assert outcomes(send(Client([answer, answer]), ONE)) == ["unclear"]


@pytest.mark.os_agnostic
def test_a_refused_login_sends_nothing() -> None:
    client = Client()
    session = open_session(app_login(), token_provider=Tokens(failure=AuthenticationError("no")), graphql_client=client)
    assert outcomes(send(client, ONE, session=session)) == ["not_sent"]
    assert client.sent == []


@pytest.mark.os_agnostic
def test_a_throttled_write_waits_and_keeps_its_key() -> None:
    client, pauses = Client([THROTTLED, DONE]), list[float]()
    assert outcomes(send(client, ONE, session=session_on(client, pauses=pauses))) == ["set"]
    assert (pauses, [key for key, _items in written(client)]) == ([5.0], ["key-1", "key-1"])


@pytest.mark.os_agnostic
def test_a_write_throttled_every_time_is_not_sent() -> None:
    assert outcomes(send(Client([THROTTLED] * TRIES), ONE)) == ["not_sent"]


@pytest.mark.os_agnostic
def test_a_closed_session_is_refused() -> None:
    session = session_on(Client())
    logout(session)
    with pytest.raises(SessionNotActiveError):
        send(Client(), ONE, session=session)


# --- the two single writes ----------------------------------------------------------------------

VARIANT = "gid://shopify/ProductVariant/1"
ITEM_OF_VARIANT: dict[str, Any] = {"data": {"productVariant": {"id": VARIANT, "inventoryItem": {"id": item(1)}}}}


def set_five(session: ShopifySession) -> object:
    return set_inventory(session, VARIANT, 5, location_id="77")


def take_two(session: ShopifySession) -> object:
    return adjust_inventory(session, VARIANT, -2, location_id="77")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("write", "operation", "entries"),
    [
        (set_five, "inventorySetQuantities", {"quantities": [{"quantity": 5}]}),
        (take_two, "inventoryAdjustQuantities", {"changes": [{"delta": -2}]}),
    ],
)
def test_a_single_write_skips_the_comparison_in_the_form_every_version_takes(
    write: Callable[[ShopifySession], object], operation: str, entries: dict[str, list[dict[str, int]]]
) -> None:
    client = Client([ITEM_OF_VARIANT, {"data": {operation: {"userErrors": []}}}, ITEM_OF_VARIANT, {"data": {operation: {"userErrors": []}}}])
    session = session_on(client)
    write(session)
    write(session)
    (_read, (query, first, _token), _again, (_same, second, _other)) = client.sent
    assert "@idempotent(key: $key)" in query
    place = {"inventoryItemId": item(1), "locationId": LOCATION, "changeFromQuantity": None}
    named = {kind: [{**place, **entry} for entry in each] for kind, each in entries.items()}
    assert first["input"] == {"name": "available", "reason": "correction", **named}
    assert first["key"]
    assert first["key"] != second["key"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("write", "operation"), [(set_five, "inventorySetQuantities"), (take_two, "inventoryAdjustQuantities")])
def test_a_refused_single_write_names_every_reason_with_its_code(write: Callable[[ShopifySession], object], operation: str) -> None:
    refused = refusal(("INVALID_LOCATION", ["input", "0", "locationId"], "no location"), (None, None, "and more"), operation=operation)
    with pytest.raises(GraphQLError) as raised:
        write(session_on(Client([ITEM_OF_VARIANT, refused])))
    assert "on field 'input.0.locationId': [INVALID_LOCATION] no location; on field 'unknown': and more" in str(raised.value)
    assert [(each.extensions or {}).get("code") for each in raised.value.errors] == ["INVALID_LOCATION", None]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("failure", [http_error(403), urllib.error.URLError(ConnectionRefusedError("no"))], ids=["403", "refused"])
def test_a_later_round_that_fails_cannot_say_nothing_changed(failure: Exception) -> None:
    # Shopify may have carried out the first round for the item it did not name.
    results = send(Client([refusal(at(1, "INVALID_INVENTORY_ITEM")), failure]), ONE, TWO)
    assert outcomes(results) == ["unclear", "refused"]


@pytest.mark.os_agnostic
def test_an_error_inside_the_result_comes_after_the_write() -> None:
    nested = ["inventorySetQuantities", "inventoryAdjustmentGroup", "changes"]
    answer = {**DONE, "errors": [{"message": "no", "path": nested, "extensions": {"code": "ACCESS_DENIED"}}]}
    assert outcomes(send(Client([answer, answer]), ONE)) == ["unclear"]
    whole = {"data": {"inventorySetQuantities": None}, "errors": [{"message": "no", "path": nested[:1], "extensions": {"code": "ACCESS_DENIED"}}]}
    assert outcomes(send(Client([whole]), ONE)) == ["not_sent"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "reply",
    [[], None, "x", {"errors": [{"message": "m", "locations": ["x"]}]}, {"errors": [{"message": "m", "extensions": "x"}]}, {"errors": "x"}],
)
def test_a_reply_of_no_known_form_keeps_what_was_set_before(reply: Any) -> None:
    many = [QuantityToSet(inventory_item_id=str(number), quantity=1, change_from=0) for number in range(1, 252)]
    assert outcomes(send(Client([DONE, reply, reply]), *many)) == ["set"] * 250 + ["unclear"]


@pytest.mark.os_agnostic
def test_an_item_that_still_holds_its_old_quantity_is_not_called_stale() -> None:
    nobody = refusal(("CHANGE_FROM_QUANTITY_STALE", ["input"], "stale"))
    regardless = QuantityToSet(inventory_item_id="3", quantity=2, change_from=None)
    results = send(Client([nobody, levels(_1=5, _2=7, _3=4)]), ONE, TWO, regardless)
    assert outcomes(results) == ["not_sent", "stale", "unclear"]
    assert [each.available for each in results] == [5, 7, 4]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "bad",
    [
        QuantityToSet(inventory_item_id="1a", quantity=1, change_from=0),
        QuantityToSet(inventory_item_id="gid://shopify/ProductVariant/1", quantity=1, change_from=0),
        QuantityToSet(inventory_item_id="1", quantity=2**31, change_from=0),
        QuantityToSet(inventory_item_id="1", quantity=1, change_from=-(2**31)),
    ],
    ids=["no number", "another thing", "quantity", "change_from"],
)
def test_one_unusable_entry_does_not_hold_up_the_others(bad: QuantityToSet) -> None:
    client = Client([DONE])
    assert outcomes(send(client, bad, TWO)) == ["refused", "set"]
    assert written(client) == [("key-1", [item(2)])]


@pytest.mark.os_agnostic
def test_an_index_may_come_as_a_number() -> None:
    answer = refusal(("INVALID_INVENTORY_ITEM", ["input", "quantities", 1, "inventoryItemId"], "unknown"))  # type: ignore[list-item]
    assert outcomes(send(Client([answer, DONE]), ONE, TWO)) == ["set", "refused"]


@pytest.mark.os_agnostic
def test_an_item_outdated_only_in_a_later_round_may_have_been_set_before() -> None:
    results = send(Client([refusal(at(1)), refusal(at(0)), levels(_1=5, _2=7)]), ONE, TWO)
    assert outcomes(results) == ["unclear", "stale"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "answer",
    [
        {**DONE, "errors": [{"message": "wait", "path": ["inventorySetQuantities", "userErrors"], "extensions": {"code": "THROTTLED"}}]},
        {**DONE, "errors": [{"message": "wait", "extensions": {"code": "THROTTLED"}}]},
        {"errors": [{"message": "wait", "extensions": {"code": "THROTTLED"}}, {"message": "down"}]},
    ],
    ids=["inside the result", "beside a result", "beside another error"],
)
def test_a_write_that_may_have_begun_is_not_repeated_as_throttled(answer: dict[str, Any]) -> None:
    pauses: list[float] = []
    client = Client([answer] * TRIES)
    assert session_on(client, pauses=pauses).execute_graphql("mutation { any }") == answer
    assert (len(client.sent), pauses) == (1, [])


@pytest.mark.os_agnostic
def test_a_refusal_of_the_second_try_cannot_say_nothing_changed() -> None:
    whole = refusal(("INVALID_LOCATION", ["input", "reason"], "no"))
    assert outcomes(send(Client([late(), whole]), ONE)) == ["unclear"]


@pytest.mark.os_agnostic
def test_an_item_outdated_in_the_second_try_may_have_been_set_by_the_first() -> None:
    assert outcomes(send(Client([late(), refusal(at(0)), levels(_1=5)]), ONE)) == ["unclear"]


@pytest.mark.os_agnostic
def test_an_error_code_of_another_type_keeps_what_was_set_before() -> None:
    many = [QuantityToSet(inventory_item_id=str(number), quantity=1, change_from=0) for number in range(1, 252)]
    odd = {"errors": [{"message": "m", "extensions": {"code": ["X"]}}]}
    assert outcomes(send(Client([DONE, odd, odd]), *many)) == ["set"] * 250 + ["unclear"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("code", ["THROTTLED", "ACCESS_DENIED"])
@pytest.mark.parametrize("path", [None, ["inventorySetQuantities"]], ids=["no path", "the write's path"])
def test_an_error_beside_a_result_is_settled_by_a_second_try(code: str, path: list[str] | None) -> None:
    answer = {**DONE, "errors": [{"message": "w", "path": path, "extensions": {"code": code}}]}
    client = Client([answer, DONE])
    assert outcomes(send(client, ONE)) == ["set"]
    assert [key for key, _items in written(client)] == ["key-1", "key-1"]
    assert outcomes(send(Client([answer, answer]), ONE)) == ["unclear"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("data", [None, {"inventorySetQuantities": None}], ids=["no data", "no result"])
def test_an_error_inside_a_result_that_did_not_come_leaves_it_open(data: dict[str, Any] | None) -> None:
    error = {"message": "w", "path": ["inventorySetQuantities", "userErrors"], "extensions": {"code": "THROTTLED"}}
    answer = {"data": data, "errors": [error]}
    assert outcomes(send(Client([answer, DONE]), ONE)) == ["set"]
    assert outcomes(send(Client([answer, answer]), ONE)) == ["unclear"]


@pytest.mark.os_agnostic
def test_an_item_refused_after_it_was_sent_before_may_have_been_set() -> None:
    refused = refusal(at(0, "ITEM_NOT_STOCKED_AT_LOCATION"))
    (after_a_lost_answer,) = send(Client([late(), refused]), ONE)
    assert (after_a_lost_answer.outcome.value, after_a_lost_answer.code) == ("unclear", "ITEM_NOT_STOCKED_AT_LOCATION")
    assert outcomes(send(Client([refused, refused]), ONE, TWO)) == ["refused", "unclear"]


@pytest.mark.os_agnostic
def test_a_value_an_error_quotes_does_not_reach_the_result() -> None:
    quoting = ValueError("Invalid header value b'a-token'")
    (result,) = send(Client([quoting, quoting]), ONE)
    assert result.outcome.value == "unclear"
    assert "a-token" not in result.detail
