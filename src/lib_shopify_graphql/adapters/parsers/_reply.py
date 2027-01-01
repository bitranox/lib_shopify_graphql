"""The parts every reply shape shares."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from ...models import Money


class ReplyPart(BaseModel):
    """A part of a reply under Shopify's own names; what is not asked for is ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore", alias_generator=to_camel)


class PagePosition(ReplyPart):
    """Whether another page follows, and how to ask for it."""

    has_next_page: bool
    end_cursor: str | None = None


class _Amount(ReplyPart):
    amount: str
    currency_code: str


class ShopAmount(ReplyPart):
    """An amount in the shop's currency."""

    shop_money: _Amount

    def money(self) -> Money:
        """Return the amount."""
        return Money.model_validate({"amount": self.shop_money.amount, "currency_code": self.shop_money.currency_code})


def money_or_none(amount: ShopAmount | None) -> Money | None:
    """Return the amount, None when there is none."""
    return None if amount is None else amount.money()


__all__ = ["PagePosition", "ReplyPart", "ShopAmount", "money_or_none"]
