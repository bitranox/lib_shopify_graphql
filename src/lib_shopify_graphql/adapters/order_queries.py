"""The queries that read orders.

Buyer data stands in the query text only when it was asked for: Shopify refuses a query that merely names
a protected field the app has no access to.
"""

from __future__ import annotations

#: How many lines of an order come with it; the rest is read per order with ORDER_LINES_QUERY.
LINES_WITH_ORDER = 20

_LINES = """
                nodes {
                    id
                    sku
                    title
                    quantity
                    currentQuantity
                    unfulfilledQuantity
                    requiresShipping
                    variant { id }
                    originalUnitPriceSet { shopMoney { amount currencyCode } }
                    discountedUnitPriceSet { shopMoney { amount currencyCode } }
                    discountedTotalSet { shopMoney { amount currencyCode } }
                }
                pageInfo { hasNextPage endCursor }
"""

_ADDRESS = "{ name firstName lastName company address1 address2 zip city provinceCode countryCodeV2 phone }"

_BUYER = f"""
            email
            shippingAddress {_ADDRESS}
            billingAddress {_ADDRESS}
"""


def _orders_query(buyer: str) -> str:
    return f"""
query Orders($first: Int!, $after: String, $search: String) {{
    orders(first: $first, after: $after, query: $search, sortKey: UPDATED_AT) {{
        nodes {{
            id
            name
            createdAt
            updatedAt
            cancelledAt
            closedAt
            test
            displayFinancialStatus
            displayFulfillmentStatus
            totalPriceSet {{ shopMoney {{ amount currencyCode }} }}
            currentTotalPriceSet {{ shopMoney {{ amount currencyCode }} }}
            subtotalPriceSet {{ shopMoney {{ amount currencyCode }} }}
            totalShippingPriceSet {{ shopMoney {{ amount currencyCode }} }}
            totalTaxSet {{ shopMoney {{ amount currencyCode }} }}
            totalDiscountsSet {{ shopMoney {{ amount currencyCode }} }}
            totalRefundedSet {{ shopMoney {{ amount currencyCode }} }}{buyer}
            lineItems(first: {LINES_WITH_ORDER}) {{{_LINES}            }}
        }}
        pageInfo {{ hasNextPage endCursor }}
    }}
}}
"""


ORDERS_QUERY = _orders_query("")
ORDERS_WITH_BUYER_QUERY = _orders_query(_BUYER)

ORDER_LINES_QUERY = f"""
query OrderLines($id: ID!, $after: String) {{
    order(id: $id) {{
            lineItems(first: 100, after: $after) {{{_LINES}            }}
    }}
}}
"""

__all__ = ["LINES_WITH_ORDER", "ORDERS_QUERY", "ORDERS_WITH_BUYER_QUERY", "ORDER_LINES_QUERY"]
