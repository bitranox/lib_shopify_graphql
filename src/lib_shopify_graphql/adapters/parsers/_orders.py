"""The replies to the order queries, and the orders in them."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from ...models import Order, OrderBuyer, OrderLine, PostalAddress
from ._reply import PagePosition, ReplyId, ReplyPart, ShopAmount, money_or_none


class _Variant(ReplyPart):
    id: ReplyId


class _Line(ReplyPart):
    id: ReplyId
    sku: str | None = None
    title: str
    quantity: int
    current_quantity: int
    unfulfilled_quantity: int
    requires_shipping: bool
    variant: _Variant | None = None
    original_unit_price_set: ShopAmount
    discounted_unit_price_set: ShopAmount
    discounted_total_set: ShopAmount

    def line(self) -> OrderLine:
        return OrderLine(
            id=self.id,
            sku=self.sku,
            title=self.title,
            variant_id=None if self.variant is None else self.variant.id,
            quantity=self.quantity,
            current_quantity=self.current_quantity,
            unfulfilled_quantity=self.unfulfilled_quantity,
            requires_shipping=self.requires_shipping,
            unit_price=self.original_unit_price_set.money(),
            discounted_unit_price=self.discounted_unit_price_set.money(),
            discounted_total=self.discounted_total_set.money(),
        )


class LinesPage(ReplyPart):
    """One page of an order's lines."""

    nodes: tuple[_Line, ...]
    page_info: PagePosition

    def lines(self) -> tuple[OrderLine, ...]:
        """Return the page's lines."""
        return tuple(node.line() for node in self.nodes)


class _Address(ReplyPart):
    name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    company: str | None = None
    address1: str | None = None
    address2: str | None = None
    zip: str | None = None
    city: str | None = None
    province_code: str | None = None
    country_code: str | None = Field(default=None, validation_alias="countryCodeV2")
    phone: str | None = None

    def address(self) -> PostalAddress:
        return PostalAddress.model_validate(self.model_dump(by_alias=False))


class OrderReply(ReplyPart):
    """One order with the first page of its lines."""

    id: ReplyId
    name: str
    created_at: datetime
    updated_at: datetime
    cancelled_at: datetime | None = None
    closed_at: datetime | None = None
    test: bool
    display_financial_status: str | None = None
    display_fulfillment_status: str
    total_price_set: ShopAmount
    current_total_price_set: ShopAmount
    subtotal_price_set: ShopAmount | None = None
    total_shipping_price_set: ShopAmount
    total_tax_set: ShopAmount | None = None
    total_discounts_set: ShopAmount | None = None
    total_refunded_set: ShopAmount
    email: str | None = None
    shipping_address: _Address | None = None
    billing_address: _Address | None = None
    line_items: LinesPage

    def order(self, *, lines: tuple[OrderLine, ...], with_buyer: bool) -> Order:
        """Return the order with these lines."""
        return Order(
            id=self.id,
            name=self.name,
            created_at=self.created_at,
            updated_at=self.updated_at,
            cancelled_at=self.cancelled_at,
            closed_at=self.closed_at,
            test=self.test,
            financial_status=self.display_financial_status,
            fulfillment_status=self.display_fulfillment_status,
            total=self.total_price_set.money(),
            current_total=self.current_total_price_set.money(),
            subtotal=money_or_none(self.subtotal_price_set),
            shipping=self.total_shipping_price_set.money(),
            tax=money_or_none(self.total_tax_set),
            discounts=money_or_none(self.total_discounts_set),
            refunded=self.total_refunded_set.money(),
            lines=lines,
            buyer=self._buyer() if with_buyer else None,
        )

    def _buyer(self) -> OrderBuyer:
        shipping, billing = self.shipping_address, self.billing_address
        return OrderBuyer(
            email=self.email,
            shipping_address=None if shipping is None else shipping.address(),
            billing_address=None if billing is None else billing.address(),
        )


class OrdersPage(ReplyPart):
    """One page of orders."""

    nodes: tuple[OrderReply, ...]
    page_info: PagePosition


class OrdersReply(ReplyPart):
    """The reply to the orders query."""

    orders: OrdersPage


class _OrderLines(ReplyPart):
    line_items: LinesPage


class OrderLinesReply(ReplyPart):
    """The reply to the query for more lines of one order; None when the order is gone."""

    order: _OrderLines | None = None


__all__ = ["LinesPage", "OrderLinesReply", "OrderReply", "OrdersPage", "OrdersReply"]
