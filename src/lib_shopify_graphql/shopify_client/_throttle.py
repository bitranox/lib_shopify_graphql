"""Waiting when Shopify asks for patience.

Every query costs points from a bucket Shopify refills within seconds. With the bucket empty it answers
``THROTTLED`` for the request as a whole and carries nothing out, so the same query, a write included, can
be sent again. An error at a place inside the result is another matter: the write itself came before it.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

#: The code Shopify refuses a query with that only has to wait.
THROTTLED = "THROTTLED"

#: The errors that say Shopify did not begin with the request; after any other one nobody can say.
_NOT_BEGUN = frozenset({THROTTLED, "ACCESS_DENIED", "MAX_COST_EXCEEDED", "SHOP_INACTIVE"})


@dataclass(frozen=True)
class ThrottleRetry:
    """How often, and after which pause, a throttled query is sent again.

    Attributes:
        pause: Seconds between two tries.
        tries: How often a query is sent in all, the first time included.
        sleep: Waits the given seconds.

    Raises:
        ValueError: The pause is negative or no finite number, or there is not even one try.
    """

    pause: float = 5.0
    tries: int = 6
    sleep: Callable[[float], None] = time.sleep

    def __post_init__(self) -> None:
        """Refuse a policy that could not be carried out."""
        if not math.isfinite(self.pause) or self.pause < 0:
            msg = f"the pause must be 0 or more seconds, not {self.pause}"
            raise ValueError(msg)
        if self.tries < 1:
            msg = f"the tries must be 1 or more, not {self.tries}"
            raise ValueError(msg)

    def run(self, send: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Return the first reply that is not throttled, or the last one when the tries are used up."""
        reply = send()
        for _again in range(self.tries - 1):
            if not is_throttled(reply):
                break
            self.sleep(self.pause)
            reply = send()
        return reply


class _Extensions(BaseModel):
    code: str | None = None


class _Error(BaseModel):
    path: tuple[str | int, ...] | None = None
    extensions: _Extensions | None = None

    @property
    def code(self) -> str | None:
        return self.extensions.code if self.extensions else None


class _Refused(BaseModel):
    data: dict[str, Any] | None = None
    errors: tuple[_Error, ...] | None = None


def before_it_began(code: object, path: Sequence[str | int] | None) -> bool:
    """Tell whether an error says that Shopify did not begin with the request.

    Args:
        code: The error's ``extensions.code``, of whatever type the reply holds.
        path: The place in the result the error names.

    Example:
        >>> before_it_began("THROTTLED", ["inventorySetQuantities"])
        True
        >>> before_it_began("THROTTLED", ["inventorySetQuantities", "userErrors"])
        False
    """
    # An error at a field inside the result comes after the mutation itself, whatever its code says.
    return isinstance(code, str) and code in _NOT_BEGUN and len(path or ()) <= 1


def holds_result(data: Mapping[str, Any] | None) -> bool:
    """Tell whether a reply's data holds a result, so that Shopify did begin with the request.

    Example:
        >>> holds_result({"inventorySetQuantities": {"userErrors": []}}), holds_result({"inventorySetQuantities": None})
        (True, False)
    """
    return any(value is not None for value in (data or {}).values())


def is_throttled(reply: dict[str, Any]) -> bool:
    """Tell whether Shopify asks for patience instead of answering, having carried nothing out.

    Example:
        >>> is_throttled({"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}]})
        True
        >>> is_throttled({"data": {}})
        False
    """
    try:
        refused = _Refused.model_validate(reply)
    except ValidationError:
        # Errors nobody can read are for the caller to judge; they ask for no patience.
        return False
    errors = refused.errors or ()
    if holds_result(refused.data):
        return False
    return any(error.code == THROTTLED for error in errors) and all(before_it_began(error.code, error.path) for error in errors)


__all__ = ["THROTTLED", "ThrottleRetry", "before_it_began", "holds_result", "is_throttled"]
