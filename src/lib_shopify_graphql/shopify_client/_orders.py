"""Reading orders."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..adapters.order_queries import ORDER_LINES_QUERY, ORDERS_QUERY, ORDERS_WITH_BUYER_QUERY
from ..adapters.parsers._orders import LinesPage, OrderLinesReply, OrderReply, OrdersPage, OrdersReply
from ..exceptions import NoUsableAnswerError
from ._asking import ask, pages

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ..models import Order, OrderLine
    from ._session import ShopifySession

#: How many orders one request asks for by default, and the most Shopify allows.
ORDERS_PAGE_SIZE = 50
_PAGE_SIZE_MAX = 250


def iter_orders(
    session: ShopifySession,
    *,
    updated_since: datetime | None = None,
    query: str | None = None,
    with_buyer: bool = False,
    page_size: int = ORDERS_PAGE_SIZE,
) -> Iterator[Order]:
    """Read orders one by one, the one changed longest ago first.

    One page is held at a time. An order that changes during the read can come twice; the later one is
    the newer. Without the ``read_all_orders`` access Shopify names only the orders of the last 60 days,
    and does not say that there are older ones.

    Args:
        session: An open session.
        updated_since: Only orders changed at this time or later. It needs a time zone.
        query: Shopify's own search, such as ``financial_status:paid``; joined with ``updated_since``.
        with_buyer: Read e-mail and addresses too. Shopify calls them protected customer data and refuses
            the whole query to an app without access to them.
        page_size: Orders per request, 1 to 250. A larger page costs more of Shopify's query points.

    Yields:
        Each order with all its lines.

    Raises:
        ValueError: The time has no time zone, or the page size is out of range. Raised at once.
        SessionNotActiveError: The session is closed.
        AuthenticationError: Shopify refused the login.
        GraphQLError: Shopify answered an error, also between two orders.
        GraphQLTimeoutError: No complete answer came in time.
        NoUsableAnswerError: Shopify could not be reached, or its reply cannot be used.

    Example:
        >>> from datetime import datetime, timedelta, timezone
        >>> since = datetime.now(timezone.utc) - timedelta(days=1)
        >>> for order in iter_orders(session, updated_since=since):  # doctest: +SKIP
        ...     print(order.name, [(line.sku, line.current_quantity) for line in order.lines])
    """
    check_page_size(page_size)
    variables = {"first": page_size, "search": _search(updated_since, query)}
    return _orders(session, variables, with_buyer=with_buyer)


def check_page_size(page_size: int) -> None:
    """Refuse a page size Shopify would refuse."""
    if not 1 <= page_size <= _PAGE_SIZE_MAX:
        msg = f"the page size must be 1 to {_PAGE_SIZE_MAX}, not {page_size}"
        raise ValueError(msg)


def _search(updated_since: datetime | None, query: str | None) -> str | None:
    """Return the search for both conditions.

    Example:
        >>> _search(datetime(2026, 5, 1, 12, 30, tzinfo=timezone.utc), "status:open")
        "updated_at:>='2026-05-01T12:30:00Z' AND (status:open)"
        >>> _search(None, None) is None
        True
    """
    parts: list[str] = []
    if updated_since is not None:
        if updated_since.utcoffset() is None:
            msg = "updated_since needs a time zone"
            raise ValueError(msg)
        # Whole seconds, rounded down: Shopify's search knows no smaller unit.
        parts.append(f"updated_at:>='{updated_since.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}'")
    if query is not None and query.strip():
        parts.append(f"({query})")
    return " AND ".join(parts) or None


def _orders(session: ShopifySession, variables: dict[str, Any], *, with_buyer: bool) -> Iterator[Order]:
    text = ORDERS_WITH_BUYER_QUERY if with_buyer else ORDERS_QUERY

    def fetch(after: str | None) -> OrdersPage:
        return ask(session, text, {**variables, "after": after}, shape=OrdersReply).orders

    for page in pages(fetch, position=lambda found: found.page_info):
        for reply in page.nodes:
            yield reply.order(lines=_all_lines(session, reply), with_buyer=with_buyer)


def _all_lines(session: ShopifySession, order: OrderReply) -> tuple[OrderLine, ...]:
    def fetch(after: str | None) -> LinesPage:
        if after is None:
            return order.line_items
        more = ask(session, ORDER_LINES_QUERY, {"id": order.id, "after": after}, shape=OrderLinesReply).order
        if more is None:
            raise NoUsableAnswerError(f"order {order.id} is gone while its lines are read", may_have_run=False)
        return more.line_items

    return tuple(line for page in pages(fetch, position=lambda found: found.page_info) for line in page.lines())


__all__ = ["ORDERS_PAGE_SIZE", "check_page_size", "iter_orders"]
