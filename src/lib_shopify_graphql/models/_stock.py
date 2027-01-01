"""Variants with their stock and their product, and the outcome of setting quantities."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from .._compat import StrEnum


class VariantStock(BaseModel):
    """A variant and what it holds at one location.

    Attributes:
        variant_id: The variant's GID.
        sku: Its SKU; None when it has none.
        inventory_item_id: The GID its quantity is set under.
        tracked: Whether Shopify counts its stock.
        stocked: Whether it is stocked at the location.
        available: The pieces for sale there, below 0 when oversold; None when it is not stocked there
            or Shopify names no quantity.
    """

    model_config = ConfigDict(frozen=True)

    variant_id: str
    sku: str | None = None
    inventory_item_id: str
    tracked: bool
    stocked: bool
    available: int | None = None


class VariantListing(BaseModel):
    """A variant and the product page it is sold on.

    Attributes:
        variant_id: The variant's GID.
        sku: Its SKU; None when it has none.
        product_id: The product's GID.
        handle: The product's name in its address.
        status: Shopify's word, such as ``ACTIVE``, ``DRAFT`` or ``ARCHIVED``.
        online_store_url: The product's page; None while the shop does not show it.
    """

    model_config = ConfigDict(frozen=True)

    variant_id: str
    sku: str | None = None
    product_id: str
    handle: str
    status: str
    online_store_url: str | None = None


class VariantMatches(BaseModel):
    """What a search by SKU found.

    Attributes:
        listings: The variants found.
        complete: False when Shopify has more than were asked for.
    """

    model_config = ConfigDict(frozen=True)

    listings: tuple[VariantListing, ...]
    complete: bool


class QuantityToSet(BaseModel):
    """The quantity one inventory item is to hold.

    Attributes:
        inventory_item_id: The inventory item's GID or number.
        quantity: The pieces it is to hold.
        change_from: The pieces it holds as far as you know. Shopify refuses the change when it holds
            another number by now, so a sale in between is not overwritten. None sets it regardless.
    """

    model_config = ConfigDict(frozen=True)

    inventory_item_id: str
    quantity: int
    change_from: int | None


class QuantityOutcome(StrEnum):
    """What became of one quantity.

    Attributes:
        SET: The item holds the quantity.
        STALE: The item holds neither ``change_from`` nor the quantity wanted; ``available`` says what.
        REFUSED: Shopify refuses this item; nothing changed.
        NOT_SENT: Shopify did not begin with the write; nothing changed.
        UNCLEAR: The write may have been carried out. Read the quantity before setting it again.
    """

    SET = "set"
    STALE = "stale"
    REFUSED = "refused"
    NOT_SENT = "not_sent"
    UNCLEAR = "unclear"


class QuantityResult(BaseModel):
    """What became of one :class:`QuantityToSet`.

    Attributes:
        inventory_item_id: The inventory item's GID.
        outcome: What happened.
        detail: Why, in Shopify's words where there are any; empty when it was set.
        code: Shopify's code for a refusal.
        available: What the item holds now, where it was read again.
    """

    model_config = ConfigDict(frozen=True)

    inventory_item_id: str
    outcome: QuantityOutcome
    detail: str = ""
    code: str | None = None
    available: int | None = None


__all__ = [
    "QuantityOutcome",
    "QuantityResult",
    "QuantityToSet",
    "VariantListing",
    "VariantMatches",
    "VariantStock",
]
