"""The queries that read variants: their stock at one location, and the product each belongs to."""

from __future__ import annotations

VARIANT_STOCK_QUERY = """
query VariantStock($first: Int!, $after: String, $location: ID!) {
    productVariantsCount(limit: null) { count }
    productVariants(first: $first, after: $after) {
        nodes {
            id
            sku
            inventoryItem {
                id
                tracked
                inventoryLevel(locationId: $location) { quantities(names: ["available"]) { name quantity } }
            }
        }
        pageInfo { hasNextPage endCursor }
    }
}
"""

STOCK_LEVELS_QUERY = """
query StockLevels($ids: [ID!]!, $location: ID!) {
    nodes(ids: $ids) {
        ... on InventoryItem {
            id
            inventoryLevel(locationId: $location) { quantities(names: ["available"]) { name quantity } }
        }
    }
}
"""

VARIANT_LISTINGS_QUERY = """
query VariantListings($first: Int!, $after: String, $search: String) {
    productVariants(first: $first, after: $after, query: $search) {
        nodes {
            id
            sku
            product { id handle status onlineStoreUrl }
        }
        pageInfo { hasNextPage endCursor }
    }
}
"""

__all__ = ["STOCK_LEVELS_QUERY", "VARIANT_LISTINGS_QUERY", "VARIANT_STOCK_QUERY"]
