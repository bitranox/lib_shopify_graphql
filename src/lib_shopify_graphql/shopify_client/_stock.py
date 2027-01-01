"""Reading variants: what each holds at a location, and the product page it is sold on."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..adapters.parsers._stock import StockLevelsReply, VariantListingsReply, VariantStockReply
from ..adapters.variant_queries import STOCK_LEVELS_QUERY, VARIANT_LISTINGS_QUERY, VARIANT_STOCK_QUERY
from ..exceptions import NoUsableAnswerError
from ..models import VariantMatches
from ._asking import ask, pages
from ._common import _normalize_gid
from ._orders import check_page_size

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from ..models import VariantListing, VariantStock
    from ._session import ShopifySession

#: The most variants a page of stock holds by default: a larger one can cost more than a query may.
STOCK_PAGE_SIZE = 100
#: The most ids one query may name.
_IDS_MAX = 250


def iter_variant_stock(session: ShopifySession, *, location_id: str, page_size: int = STOCK_PAGE_SIZE) -> Iterator[VariantStock]:
    """Read every variant of the shop with the quantity it holds at one location.

    Shopify also says how many variants there are. When another number came, the read ends in an error
    after the last variant, so act on the result only once the loop is through.

    Args:
        session: An open session.
        location_id: The location's GID or number.
        page_size: Variants per request, 1 to 250.

    Yields:
        Each variant.

    Raises:
        ValueError: The page size is out of range. Raised at once.
        SessionNotActiveError: The session is closed.
        AuthenticationError: Shopify refused the login.
        GraphQLError: Shopify answered an error.
        GraphQLTimeoutError: No complete answer came in time.
        NoUsableAnswerError: Shopify could not be reached, its reply cannot be used, or not every
            variant came.

    Example:
        >>> held = {each.sku: each.available for each in iter_variant_stock(session, location_id="1")}  # doctest: +SKIP
    """
    check_page_size(page_size)
    return _variant_stock(session, _normalize_gid(location_id, "Location"), page_size)


def _variant_stock(session: ShopifySession, location: str, page_size: int) -> Iterator[VariantStock]:
    def fetch(after: str | None) -> VariantStockReply:
        variables = {"first": page_size, "after": after, "location": location}
        return ask(session, VARIANT_STOCK_QUERY, variables, shape=VariantStockReply)

    came: set[str] = set()
    announced = 0
    for page in pages(fetch, position=lambda found: found.product_variants.page_info):
        announced = page.product_variants_count.count
        for variant in page.variants():
            came.add(variant.variant_id)
            yield variant
    if len(came) != announced:
        raise NoUsableAnswerError(f"{len(came)} of {announced} product variants came", may_have_run=False)


def get_stock_levels(session: ShopifySession, inventory_item_ids: Sequence[str], *, location_id: str) -> dict[str, int]:
    """Read what some inventory items hold at one location.

    Args:
        session: An open session.
        inventory_item_ids: The items' GIDs or numbers.
        location_id: The location's GID or number.

    Returns:
        The available pieces by the item's GID. An item Shopify does not know, or that is not stocked
        there, is missing.

    Raises:
        SessionNotActiveError: The session is closed.
        AuthenticationError: Shopify refused the login.
        GraphQLError: Shopify answered an error.
        GraphQLTimeoutError: No complete answer came in time.
        NoUsableAnswerError: Shopify could not be reached, or its reply cannot be used.
    """
    ids = [_normalize_gid(each, "InventoryItem") for each in inventory_item_ids]
    location = _normalize_gid(location_id, "Location")
    found: dict[str, int] = {}
    for start in range(0, len(ids), _IDS_MAX):
        variables = {"ids": ids[start : start + _IDS_MAX], "location": location}
        found |= ask(session, STOCK_LEVELS_QUERY, variables, shape=StockLevelsReply).available()
    return found


def iter_variant_listings(session: ShopifySession, *, page_size: int = _IDS_MAX) -> Iterator[VariantListing]:
    """Read every variant of the shop with its product and the address of its page.

    Args:
        session: An open session.
        page_size: Variants per request, 1 to 250.

    Yields:
        Each variant.

    Raises:
        ValueError: The page size is out of range. Raised at once.
        SessionNotActiveError: The session is closed.
        AuthenticationError: Shopify refused the login.
        GraphQLError: Shopify answered an error.
        GraphQLTimeoutError: No complete answer came in time.
        NoUsableAnswerError: Shopify could not be reached, or its reply cannot be used.
    """
    check_page_size(page_size)

    def fetch(after: str | None) -> VariantListingsReply:
        variables = {"first": page_size, "after": after, "search": None}
        return ask(session, VARIANT_LISTINGS_QUERY, variables, shape=VariantListingsReply)

    return (listing for page in pages(fetch, position=lambda found: found.product_variants.page_info) for listing in page.listings())


def find_variant_listings(session: ShopifySession, sku: str, *, limit: int = 10) -> VariantMatches:
    """Search the variants with a SKU, in one request.

    Shopify's search ignores case and can name near matches: compare the SKUs when it matters.

    Args:
        session: An open session.
        sku: The SKU to search for.
        limit: The most variants to return, 1 to 250.

    Returns:
        The variants found, and whether these are all.

    Raises:
        ValueError: The SKU is empty or holds a control character, or the limit is out of range.
        SessionNotActiveError: The session is closed.
        AuthenticationError: Shopify refused the login.
        GraphQLError: Shopify answered an error.
        GraphQLTimeoutError: No complete answer came in time.
        NoUsableAnswerError: Shopify could not be reached, or its reply cannot be used.
    """
    check_page_size(limit)
    variables = {"first": limit, "after": None, "search": sku_search(sku)}
    found = ask(session, VARIANT_LISTINGS_QUERY, variables, shape=VariantListingsReply)
    return VariantMatches(listings=found.listings(), complete=not found.product_variants.page_info.has_next_page)


def sku_search(sku: str) -> str:
    """Return Shopify's search for a SKU, as a phrase with its quotes and backslashes escaped.

    Raises:
        ValueError: The SKU is empty or holds a character that is not printable.

    Example:
        >>> sku_search("ABC-1")
        'sku:"ABC-1"'
        >>> print(sku_search('5" x 7'))
        sku:"5\\" x 7"
    """
    if not sku.strip() or not sku.isprintable():
        msg = "a SKU to search for is not empty and holds no control character"
        raise ValueError(msg)
    escaped = sku.replace("\\", "\\\\").replace('"', '\\"')
    return f'sku:"{escaped}"'


__all__ = [
    "STOCK_PAGE_SIZE",
    "find_variant_listings",
    "get_stock_levels",
    "iter_variant_listings",
    "iter_variant_stock",
    "sku_search",
]
