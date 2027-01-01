"""The parts every reply shape shares."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from ...models import Money

#: An id as Shopify writes it; a caller takes the number out of it.
ReplyId = Annotated[str, Field(pattern=r"^gid://shopify/[A-Za-z]{1,64}/[0-9]{1,20}$")]


class ReplyPart(BaseModel):
    """A part of a reply under Shopify's own names; what is not asked for is ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore", alias_generator=to_camel)


class PagePosition(ReplyPart):
    """Whether another page follows, and how to ask for it."""

    has_next_page: bool
    end_cursor: str | None = None


class _Amount(ReplyPart):
    amount: Decimal
    currency_code: str = Field(min_length=3, max_length=3)


class ShopAmount(ReplyPart):
    """An amount in the shop's currency."""

    shop_money: _Amount

    def money(self) -> Money:
        """Return the amount."""
        return Money(amount=self.shop_money.amount, currency_code=self.shop_money.currency_code)


def money_or_none(amount: ShopAmount | None) -> Money | None:
    """Return the amount, None when there is none."""
    return None if amount is None else amount.money()


__all__ = ["PagePosition", "ReplyId", "ReplyPart", "ShopAmount", "money_or_none"]
