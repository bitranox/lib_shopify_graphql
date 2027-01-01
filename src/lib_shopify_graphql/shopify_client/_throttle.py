"""Waiting when Shopify asks for patience.

Every query costs points from a bucket Shopify refills within seconds. With the bucket empty it answers
``THROTTLED`` and carries nothing out, so the same query, a write included, can be sent again.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable

#: The code Shopify refuses a query with that only has to wait.
THROTTLED = "THROTTLED"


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
    extensions: _Extensions | None = None


class _Refused(BaseModel):
    errors: tuple[_Error, ...] | None = None


def is_throttled(reply: dict[str, Any]) -> bool:
    """Tell whether Shopify asks for patience instead of answering.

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
    return any(error.extensions is not None and error.extensions.code == THROTTLED for error in refused.errors or ())


__all__ = ["THROTTLED", "ThrottleRetry", "is_throttled"]
