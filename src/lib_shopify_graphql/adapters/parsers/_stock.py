"""The replies to the variant queries and to the write of quantities."""

from __future__ import annotations

from pydantic import ConfigDict

from ...models import VariantListing, VariantStock
from ._reply import PagePosition, ReplyId, ReplyPart

_AVAILABLE = "available"


class _Quantity(ReplyPart):
    name: str
    quantity: int


class _Level(ReplyPart):
    quantities: tuple[_Quantity, ...]

    def available(self) -> int | None:
        return next((each.quantity for each in self.quantities if each.name == _AVAILABLE), None)


class _Item(ReplyPart):
    # Without an id: Shopify answers an empty object for an id that names something else.
    id: ReplyId | None = None
    inventory_level: _Level | None = None


class StockLevelsReply(ReplyPart):
    """The reply to the query for some items' quantities."""

    nodes: tuple[_Item | None, ...]

    def available(self) -> dict[str, int]:
        """Return the quantity of each item that has one."""
        found: dict[str, int] = {}
        for node in self.nodes:
            held = None if node is None or node.inventory_level is None else node.inventory_level.available()
            if node is not None and node.id is not None and held is not None:
                found[node.id] = held
        return found


class _TrackedItem(ReplyPart):
    id: ReplyId
    tracked: bool
    inventory_level: _Level | None = None


class _StockVariant(ReplyPart):
    id: ReplyId
    sku: str | None = None
    inventory_item: _TrackedItem

    def stock(self) -> VariantStock:
        level = self.inventory_item.inventory_level
        return VariantStock(
            variant_id=self.id,
            sku=self.sku,
            inventory_item_id=self.inventory_item.id,
            tracked=self.inventory_item.tracked,
            stocked=level is not None,
            available=None if level is None else level.available(),
        )


class _StockVariants(ReplyPart):
    nodes: tuple[_StockVariant, ...]
    page_info: PagePosition


class _Count(ReplyPart):
    count: int


class VariantStockReply(ReplyPart):
    """The reply to the query for every variant's stock."""

    product_variants_count: _Count
    product_variants: _StockVariants

    def variants(self) -> tuple[VariantStock, ...]:
        """Return the page's variants."""
        return tuple(node.stock() for node in self.product_variants.nodes)


class _Product(ReplyPart):
    id: ReplyId
    handle: str
    status: str
    online_store_url: str | None = None


class _ListedVariant(ReplyPart):
    id: ReplyId
    sku: str | None = None
    product: _Product

    def listing(self) -> VariantListing:
        return VariantListing(
            variant_id=self.id,
            sku=self.sku,
            product_id=self.product.id,
            handle=self.product.handle,
            status=self.product.status,
            online_store_url=self.product.online_store_url,
        )


class _ListedVariants(ReplyPart):
    nodes: tuple[_ListedVariant, ...]
    page_info: PagePosition


class VariantListingsReply(ReplyPart):
    """The reply to the query for variants with their product."""

    product_variants: _ListedVariants

    def listings(self) -> tuple[VariantListing, ...]:
        """Return the page's variants."""
        return tuple(node.listing() for node in self.product_variants.nodes)


class WriteError(ReplyPart):
    """One refusal of a write; an index in its path may come as a number."""

    model_config = ConfigDict(coerce_numbers_to_str=True)

    code: str | None = None
    field: tuple[str, ...] | None = None
    message: str = ""


class _Written(ReplyPart):
    user_errors: tuple[WriteError, ...]


class SetQuantitiesReply(ReplyPart):
    """The reply to a write of quantities."""

    inventory_set_quantities: _Written


__all__ = ["SetQuantitiesReply", "StockLevelsReply", "VariantListingsReply", "VariantStockReply", "WriteError"]
