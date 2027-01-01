"""Reading orders: which are asked for, every page and line, and the buyer only on request."""

from __future__ import annotations

import urllib.error
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.message import Message
from typing import Any

import pydantic_core
import pytest
from shopify_stand_ins import THROTTLED, Client, Tokens, app_login, session_on

from lib_shopify_graphql import (
    AuthenticationError,
    GraphQLError,
    Money,
    NoUsableAnswerError,
    OrderLine,
    PostalAddress,
    SessionNotActiveError,
    iter_orders,
    login,
    logout,
)

ADDRESS: dict[str, Any] = {
    "name": "Ada Example",
    "firstName": "Ada",
    "lastName": "Example",
    "company": None,
    "address1": "Main Street 1",
    "address2": "Door 2",
    "zip": "1010",
    "city": "Vienna",
    "provinceCode": None,
    "countryCodeV2": "AT",
    "phone": "+43 1 234",
}


def amount(value: str) -> dict[str, Any]:
    return {"shopMoney": {"amount": value, "currencyCode": "EUR"}}


def position(following: str | None = None) -> dict[str, Any]:
    return {"hasNextPage": following is not None, "endCursor": following}


def line(number: int, **changed: Any) -> dict[str, Any]:
    return {
        "id": f"gid://shopify/LineItem/{number}",
        "sku": f"SKU-{number}",
        "title": f"Product {number}",
        "quantity": 3,
        "currentQuantity": 2,
        "unfulfilledQuantity": 1,
        "requiresShipping": True,
        "variant": {"id": f"gid://shopify/ProductVariant/{number}"},
        "originalUnitPriceSet": amount("10.00"),
        "discountedUnitPriceSet": amount("9.00"),
        "discountedTotalSet": amount("27.00"),
        **changed,
    }


def order(number: int, *lines: dict[str, Any], more_lines: str | None = None, **changed: Any) -> dict[str, Any]:
    return {
        "id": f"gid://shopify/Order/{number}",
        "name": f"#{number}",
        "createdAt": "2026-05-01T10:00:00Z",
        "updatedAt": "2026-05-02T11:30:00Z",
        "cancelledAt": None,
        "closedAt": None,
        "test": False,
        "displayFinancialStatus": "PAID",
        "displayFulfillmentStatus": "UNFULFILLED",
        "totalPriceSet": amount("32.00"),
        "currentTotalPriceSet": amount("23.00"),
        "subtotalPriceSet": amount("27.00"),
        "totalShippingPriceSet": amount("5.00"),
        "totalTaxSet": amount("5.33"),
        "totalDiscountsSet": amount("3.00"),
        "totalRefundedSet": amount("9.00"),
        "lineItems": {"nodes": list(lines), "pageInfo": position(more_lines)},
        **changed,
    }


def page(*orders: dict[str, Any], following: str | None = None) -> dict[str, Any]:
    return {"data": {"orders": {"nodes": list(orders), "pageInfo": position(following)}}}


def more(*lines: dict[str, Any], following: str | None = None) -> dict[str, Any]:
    return {"data": {"order": {"lineItems": {"nodes": list(lines), "pageInfo": position(following)}}}}


@pytest.mark.os_agnostic
def test_an_order_comes_with_its_amounts_times_and_lines() -> None:
    (found,) = iter_orders(session_on(Client([page(order(1001, line(1)))])))
    assert (found.id, found.name, found.test) == ("gid://shopify/Order/1001", "#1001", False)
    assert (found.created_at, found.updated_at) == (
        datetime(2026, 5, 1, 10, tzinfo=timezone.utc),
        datetime(2026, 5, 2, 11, 30, tzinfo=timezone.utc),
    )
    assert (found.cancelled_at, found.closed_at) == (None, None)
    assert (found.financial_status, found.fulfillment_status) == ("PAID", "UNFULFILLED")
    amounts = (found.total, found.current_total, found.subtotal, found.shipping, found.tax, found.discounts, found.refunded)
    assert [each.amount if each else None for each in amounts] == [Decimal(value) for value in ("32.00", "23.00", "27.00", "5.00", "5.33", "3.00", "9.00")]
    assert found.lines == (
        OrderLine(
            id="gid://shopify/LineItem/1",
            sku="SKU-1",
            title="Product 1",
            variant_id="gid://shopify/ProductVariant/1",
            quantity=3,
            current_quantity=2,
            unfulfilled_quantity=1,
            requires_shipping=True,
            unit_price=Money(amount=Decimal("10.00"), currency_code="EUR"),
            discounted_unit_price=Money(amount=Decimal("9.00"), currency_code="EUR"),
            discounted_total=Money(amount=Decimal("27.00"), currency_code="EUR"),
        ),
    )


@pytest.mark.os_agnostic
def test_what_shopify_leaves_empty_is_none() -> None:
    empty = dict.fromkeys(["displayFinancialStatus", "subtotalPriceSet", "totalTaxSet", "totalDiscountsSet"])
    answer = page(order(1, line(1, sku=None, variant=None), **empty))
    (found,) = iter_orders(session_on(Client([answer])))
    assert (found.financial_status, found.subtotal, found.tax, found.discounts) == (None, None, None, None)
    assert (found.lines[0].sku, found.lines[0].variant_id) == (None, None)


@pytest.mark.os_agnostic
def test_a_status_and_a_cancellation_nobody_foresaw_come_through() -> None:
    answer = page(order(1, displayFulfillmentStatus="SOMETHING_NEW", cancelledAt="2026-05-03T00:00:00Z"))
    (found,) = iter_orders(session_on(Client([answer])))
    assert found.fulfillment_status == "SOMETHING_NEW"
    assert found.cancelled_at == datetime(2026, 5, 3, tzinfo=timezone.utc)


@pytest.mark.os_agnostic
def test_every_page_is_read_and_only_when_it_is_needed() -> None:
    client = Client([page(order(1), order(2), following="c1"), page(order(3))])
    orders = iter_orders(session_on(client))
    assert client.sent == []
    assert [next(orders).name, next(orders).name] == ["#1", "#2"]
    assert len(client.sent) == 1
    assert [each.name for each in orders] == ["#3"]
    assert [variables["after"] for _query, variables, _token in client.sent] == [None, "c1"]


@pytest.mark.os_agnostic
def test_an_order_with_many_lines_has_them_all() -> None:
    client = Client([page(order(7, line(1), more_lines="l1")), more(line(2), following="l2"), more(line(3))])
    (found,) = iter_orders(session_on(client))
    assert [each.sku for each in found.lines] == ["SKU-1", "SKU-2", "SKU-3"]
    assert [variables for _query, variables, _token in client.sent[1:]] == [
        {"id": "gid://shopify/Order/7", "after": "l1"},
        {"id": "gid://shopify/Order/7", "after": "l2"},
    ]


@pytest.mark.os_agnostic
def test_an_order_deleted_while_its_lines_are_read_is_an_error() -> None:
    client = Client([page(order(7, line(1), more_lines="l1")), {"data": {"order": None}}])
    with pytest.raises(NoUsableAnswerError, match="is gone"):
        list(iter_orders(session_on(client)))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("asked", "search"),
    [
        ({}, None),
        ({"query": "  "}, None),
        ({"query": "status:open OR status:closed"}, "(status:open OR status:closed)"),
        ({"updated_since": datetime(2026, 5, 1, 12, 30, 9, 999999, tzinfo=timezone.utc)}, "updated_at:>='2026-05-01T12:30:09Z'"),
        ({"updated_since": datetime(2026, 5, 1, 1, tzinfo=timezone(timedelta(hours=2)))}, "updated_at:>='2026-04-30T23:00:00Z'"),
        (
            {"updated_since": datetime(2026, 5, 1, tzinfo=timezone.utc), "query": "a OR b"},
            "updated_at:>='2026-05-01T00:00:00Z' AND (a OR b)",
        ),
    ],
)
def test_the_search_names_what_was_asked_for(asked: dict[str, Any], search: str | None) -> None:
    client = Client([page()])
    assert list(iter_orders(session_on(client), page_size=7, **asked)) == []
    assert client.sent[0][1] == {"first": 7, "after": None, "search": search}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("asked", [{"updated_since": datetime(2026, 5, 1)}, {"page_size": 0}, {"page_size": 251}])
def test_an_impossible_request_is_refused_before_the_loop(asked: dict[str, Any]) -> None:
    client = Client()
    with pytest.raises(ValueError, match=r"time zone|page size"):
        iter_orders(session_on(client), **asked)


BUYER_WORDS = ("email", "shippingAddress", "billingAddress", "phone")


@pytest.mark.os_agnostic
def test_the_buyer_is_not_even_named_unless_asked_for() -> None:
    client = Client([page(order(1, email="ada@example.com", shippingAddress=ADDRESS))])
    (found,) = iter_orders(session_on(client))
    assert found.buyer is None
    assert [word for word in BUYER_WORDS if word in client.sent[0][0]] == []


@pytest.mark.os_agnostic
def test_the_buyer_comes_with_both_addresses_when_asked_for() -> None:
    client = Client([page(order(1, email="ada@example.com", shippingAddress=ADDRESS, billingAddress=None))])
    (found,) = iter_orders(session_on(client), with_buyer=True)
    assert [word for word in BUYER_WORDS if word not in client.sent[0][0]] == []
    assert found.buyer is not None
    assert (found.buyer.email, found.buyer.billing_address) == ("ada@example.com", None)
    assert found.buyer.shipping_address == PostalAddress(
        name="Ada Example",
        first_name="Ada",
        last_name="Example",
        address1="Main Street 1",
        address2="Door 2",
        zip="1010",
        city="Vienna",
        country_code="AT",
        phone="+43 1 234",
    )


@pytest.mark.os_agnostic
def test_an_unreadable_reply_never_quotes_the_buyer() -> None:
    broken = page(order(1, email="ada@example.com", createdAt="ada@example.com"))
    with pytest.raises(NoUsableAnswerError, match=r"not the shape asked for: 1 problem") as refused:
        list(iter_orders(session_on(Client([broken])), with_buyer=True))
    assert "ada" not in str(refused.value)
    assert (refused.value.__cause__, refused.value.__context__) == (None, None)


def no_json() -> Exception:
    """Return what the library's own client raises for a web page in place of a reply."""
    with pytest.raises(ValueError, match="line 1") as raised:
        pydantic_core.from_json(b"<html>")
    return raised.value


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({"data": None}, "no data"),
        ({}, "no data"),
        ({"errors": "down"}, "not the shape"),
        ({"errors": ["down"], "data": {}}, "not the shape"),
        ({"data": {"orders": 3}}, "not the shape"),
        (urllib.error.HTTPError("https://example.invalid", 503, "down", Message(), None), "503"),
        (ConnectionResetError("reset"), "reset"),
        (no_json(), "no readable JSON"),
    ],
)
def test_no_usable_answer_is_one_kind_of_error(answer: dict[str, Any] | Exception, reason: str) -> None:
    with pytest.raises(NoUsableAnswerError, match=reason):
        list(iter_orders(session_on(Client([answer]))))


@pytest.mark.os_agnostic
def test_an_error_shopify_answers_keeps_its_code() -> None:
    answer = {"errors": [{"message": "no access", "extensions": {"code": "ACCESS_DENIED"}}], "data": None}
    with pytest.raises(GraphQLError, match="ACCESS_DENIED"):
        list(iter_orders(session_on(Client([answer]))))


@pytest.mark.os_agnostic
def test_a_throttled_page_is_asked_for_again() -> None:
    pauses: list[float] = []
    assert len(list(iter_orders(session_on(Client([THROTTLED, page(order(1))]), pauses=pauses)))) == 1
    assert pauses == [5.0]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("cursors", [["c", "c"], [None]])
def test_a_list_that_names_no_next_page_ends_in_an_error(cursors: list[str | None]) -> None:
    answers = [page(order(1)) for _each in cursors]
    for answer, cursor in zip(answers, cursors, strict=True):
        answer["data"]["orders"]["pageInfo"] = {"hasNextPage": True, "endCursor": cursor}
    with pytest.raises(NoUsableAnswerError, match="next page"):
        list(iter_orders(session_on(Client(list(answers)))))


@pytest.mark.os_agnostic
def test_a_closed_session_reads_nothing() -> None:
    shop = {"data": {"shop": {"name": "Test"}}}
    client = Client([shop])
    for session in (session_on(Client()), login(app_login(), token_provider=Tokens(), graphql_client=client)):
        logout(session)
        with pytest.raises(SessionNotActiveError):
            list(iter_orders(session))
    assert len(client.sent) == 1


@pytest.mark.os_agnostic
@pytest.mark.parametrize("wrong", [{"amount": "", "currencyCode": "EUR"}, {"amount": "1.00", "currencyCode": "EURO"}], ids=["amount", "currency"])
def test_an_unreadable_amount_is_the_one_kind_of_error(wrong: dict[str, str]) -> None:
    with pytest.raises(NoUsableAnswerError, match="not the shape"):
        list(iter_orders(session_on(Client([page(order(1, line(1), totalPriceSet={"shopMoney": wrong}))]))))


@pytest.mark.os_agnostic
def test_a_list_that_runs_in_a_circle_ends_in_an_error() -> None:
    circle = [page(order(number, line(1)), following="ab"[number % 2]) for number in range(20)]
    with pytest.raises(NoUsableAnswerError, match="next page"):
        list(iter_orders(session_on(Client(list(circle)))))


@pytest.mark.os_agnostic
def test_a_login_refused_twice_is_an_authentication_error() -> None:
    refused = [urllib.error.HTTPError("https://example.invalid", 401, "Unauthorized", Message(), None) for _ in range(2)]
    with pytest.raises(AuthenticationError, match="401") as caught:
        list(iter_orders(session_on(Client(list(refused)))))
    assert (caught.value.__cause__, caught.value.__context__) == (None, None)


@pytest.mark.os_agnostic
def test_a_cursor_named_twice_in_a_row_ends_the_list_at_once() -> None:
    client = Client([page(order(number, line(1)), following=cursor) for number, cursor in enumerate("abcccccc")])
    with pytest.raises(NoUsableAnswerError, match="next page"):
        list(iter_orders(session_on(client)))
    assert len(client.sent) == 4
