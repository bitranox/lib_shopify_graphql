"""Orders as Shopify holds them now."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from ._entities import Money


class PostalAddress(BaseModel):
    """A shipping or billing address, each part as the buyer typed it."""

    model_config = ConfigDict(frozen=True)

    name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    company: str | None = None
    address1: str | None = None
    address2: str | None = None
    zip: str | None = None
    city: str | None = None
    province_code: str | None = None
    country_code: str | None = None
    phone: str | None = None


class OrderBuyer(BaseModel):
    """Who bought: personal data, read only when asked for.

    Attributes:
        email: The address the order was placed with.
        shipping_address: Where it goes; None for an order that is not shipped.
        billing_address: Who pays.
    """

    model_config = ConfigDict(frozen=True)

    email: str | None = None
    shipping_address: PostalAddress | None = None
    billing_address: PostalAddress | None = None


class OrderLine(BaseModel):
    """One position of an order.

    Attributes:
        id: The line's GID.
        sku: The variant's SKU when it was ordered; None for a line without one.
        title: The product's title when it was ordered.
        variant_id: The variant's GID; None for a free line, or when the variant was deleted.
        quantity: The pieces ordered.
        current_quantity: The pieces still ordered, without those removed or refunded since.
        unfulfilled_quantity: The pieces not shipped yet.
        requires_shipping: Whether the line is shipped at all.
        unit_price: The price of one piece before any discount.
        discounted_unit_price: The price of one piece after the line's own discounts.
        discounted_total: The line's amount after its own discounts, for ``quantity`` pieces.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    sku: str | None = None
    title: str
    variant_id: str | None = None
    quantity: int
    current_quantity: int
    unfulfilled_quantity: int
    requires_shipping: bool
    unit_price: Money
    discounted_unit_price: Money
    discounted_total: Money


class Order(BaseModel):
    """An order with all its lines. Every amount is in the shop's own currency.

    Attributes:
        id: The order's GID.
        name: The number shop and buyer see, such as ``#1001``.
        created_at: When it was placed.
        updated_at: When anything about it changed last.
        cancelled_at: When it was cancelled; None while it stands.
        closed_at: When it was archived.
        test: Whether it was placed in test mode.
        financial_status: Shopify's word, such as ``PAID`` or ``PARTIALLY_REFUNDED``. Plain text, since
            Shopify adds values.
        fulfillment_status: Shopify's word, such as ``UNFULFILLED`` or ``ON_HOLD``.
        total: What was ordered, shipping and tax included.
        current_total: The same after removals and refunds.
        subtotal: The lines after discounts, without shipping.
        shipping: The shipping charge.
        tax: The tax.
        discounts: All discounts together.
        refunded: What was paid back.
        lines: Every line.
        buyer: Who bought; None unless it was asked for.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    created_at: datetime
    updated_at: datetime
    cancelled_at: datetime | None = None
    closed_at: datetime | None = None
    test: bool
    financial_status: str | None = None
    fulfillment_status: str
    total: Money
    current_total: Money
    subtotal: Money | None = None
    shipping: Money
    tax: Money | None = None
    discounts: Money | None = None
    refunded: Money
    lines: tuple[OrderLine, ...]
    buyer: OrderBuyer | None = None


__all__ = ["Order", "OrderBuyer", "OrderLine", "PostalAddress"]
