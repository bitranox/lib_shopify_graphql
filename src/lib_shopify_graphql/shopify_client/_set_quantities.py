"""Setting many quantities in few writes, with an answer for every item.

Each write names the quantity it replaces, so Shopify itself refuses it when a sale came in between. A write
whose answer got lost is sent once more under the same idempotency key, which Shopify carries out at most
once.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from ..adapters.mutations import INVENTORY_SET_QUANTITIES_MUTATION
from ..adapters.parsers._stock import SetQuantitiesReply, WriteError
from ..exceptions import SessionNotActiveError, ShopifyError
from ..models import InventoryQuantityName, InventoryReason, QuantityOutcome, QuantityResult
from ._asking import ask, may_have_run
from ._common import _normalize_gid
from ._stock import get_stock_levels

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from ..models import QuantityToSet
    from ._session import ShopifySession

#: The most quantities one write holds.
QUANTITIES_PER_WRITE = 250
#: How often one write is sent again without the items Shopify named in its refusal.
ROUNDS_MAX = 10

#: The item no longer holds the quantity named as the one to replace.
_STALE = "CHANGE_FROM_QUANTITY_STALE"
#: Refusals about the idempotency key: an earlier write under it may be under way.
_KEY_IN_USE = "IDEMPOTENCY_"
_ENTRIES = "quantities"
_ITEM = re.compile(r"gid://shopify/InventoryItem/[0-9]{1,20}")
#: The largest whole number of a GraphQL query.
_INT_MAX = 2**31 - 1


@dataclass(frozen=True)
class _Said:
    """An outcome, before it is known whose it is."""

    outcome: QuantityOutcome
    detail: str = ""
    code: str | None = None
    available: int | None = None


@dataclass(frozen=True)
class _Named:
    """The entries of a write Shopify named, by their place in it.

    ``sent_before``: an earlier try of the same write got no answer, so Shopify may have carried it out.
    """

    stale: tuple[int, ...]
    refused: dict[int, _Said]
    sent_before: bool = False


@dataclass(frozen=True)
class _Writer:
    session: ShopifySession
    location: str
    reason: InventoryReason
    new_key: Callable[[], str]


def set_inventory_quantities(
    session: ShopifySession,
    quantities: Sequence[QuantityToSet],
    *,
    location_id: str,
    reason: InventoryReason = InventoryReason.CORRECTION,
    new_key: Callable[[], str] = lambda: str(uuid.uuid4()),
) -> tuple[QuantityResult, ...]:
    """Set the available quantity of many inventory items at one location.

    Up to 250 items go into one write. Shopify names the items it refuses, and the others are sent again
    without them: give ``change_from``, so that no sale made in between is overwritten. Nothing about
    Shopify is raised: a failure is the outcome of the items it concerns, so what was set before it is
    never lost.

    Args:
        session: An open session. With :func:`open_session` a throttled write waits and goes out again.
        quantities: The items with the quantity each is to hold. Name an item once.
        location_id: The location's GID or number.
        reason: The reason Shopify notes.
        new_key: Makes the idempotency key of one write.

    Returns:
        One result per entry, in the order given.

    Raises:
        SessionNotActiveError: The session is closed.

    Example:
        >>> from lib_shopify_graphql import QuantityToSet
        >>> wanted = [QuantityToSet(inventory_item_id="11", quantity=4, change_from=5)]
        >>> for each in set_inventory_quantities(session, wanted, location_id="1"):  # doctest: +SKIP
        ...     print(each.inventory_item_id, each.outcome, each.detail)
    """
    if not session.is_active:
        raise SessionNotActiveError("Session is not active. Please login first.")
    writer = _Writer(session, _normalize_gid(location_id, "Location"), reason, new_key)
    results: list[QuantityResult] = []
    for start in range(0, len(quantities), QUANTITIES_PER_WRITE):
        part = quantities[start : start + QUANTITIES_PER_WRITE]
        results += [_result(entry, said) for entry, said in zip(part, _send(writer, part), strict=True)]
    return tuple(results)


def _result(entry: QuantityToSet, said: _Said) -> QuantityResult:
    return QuantityResult(
        inventory_item_id=_item(entry),
        outcome=said.outcome,
        detail=said.detail,
        code=said.code,
        available=said.available,
    )


def _send(writer: _Writer, part: Sequence[QuantityToSet]) -> list[_Said]:
    """Send one write, again without the entries Shopify names, until it takes the rest.

    Shopify does not document whether the entries it did not name were carried out. Sending them again is
    safe where a quantity to replace is named: one carried out before is stale by then, and the read that
    follows finds the wanted quantity. For the same reason nobody can say of a later round that nothing
    changed, so its failure leaves the outcome open.
    """
    said = {number: refusal for number, entry in enumerate(part) if (refusal := _unusable(entry)) is not None}
    stale: list[int] = []
    sent_before: set[int] = set()
    waiting = [number for number in range(len(part)) if number not in said]
    for round_ in range(ROUNDS_MAX):
        if not waiting:
            break
        verdict = _write(writer, [part[number] for number in waiting])
        if isinstance(verdict, _Said):
            said.update(dict.fromkeys(waiting, _open_end(verdict) if round_ else verdict))
            waiting = []
            break
        stale += [waiting[place] for place in verdict.stale]
        again = bool(round_) or verdict.sent_before
        if again:
            sent_before.update(waiting[place] for place in verdict.stale)
        said.update({waiting[place]: _open_end(refusal) if again else refusal for place, refusal in verdict.refused.items()})
        waiting = [number for place, number in enumerate(waiting) if place not in {*verdict.stale, *verdict.refused}]
    used_up = _Said(QuantityOutcome.UNCLEAR, f"Shopify refused other items {ROUNDS_MAX} times")
    said.update(dict.fromkeys(waiting, used_up))
    settled = _settled(writer, {number: part[number] for number in stale})
    said.update({number: _open_end(each) if number in sent_before else each for number, each in settled.items()})
    return [said[number] for number in range(len(part))]


#: The outcomes that say the item holds what it held.
_NOTHING_CHANGED = frozenset({QuantityOutcome.NOT_SENT, QuantityOutcome.REFUSED})


def _open_end(said: _Said) -> _Said:
    """What is left of "nothing changed" or "refused" once an earlier round or try has sent the entry."""
    return replace(said, outcome=QuantityOutcome.UNCLEAR) if said.outcome in _NOTHING_CHANGED else said


def _unusable(entry: QuantityToSet) -> _Said | None:
    # Shopify refuses a whole write over one value of the wrong form, and names nobody.
    if _ITEM.fullmatch(_item(entry)) is None:
        return _Said(QuantityOutcome.REFUSED, "its id is not one of an inventory item")
    if any(abs(number) > _INT_MAX for number in (entry.quantity, entry.change_from or 0)):
        return _Said(QuantityOutcome.REFUSED, "its quantity is beyond what Shopify can hold")
    return None


def _write(writer: _Writer, entries: Sequence[QuantityToSet]) -> _Said | _Named:
    """Send one write; one answer for all its entries, or the entries Shopify named."""
    variables = {"key": writer.new_key(), "input": _input(writer, entries)}
    try:
        reply = _ask_write(writer.session, variables)
    except ShopifyError as first:
        if not may_have_run(first):
            return _Said(QuantityOutcome.NOT_SENT, str(first))
        try:
            reply = _ask_write(writer.session, variables)
        except ShopifyError as second:
            # Whatever the second failure says, the first one left the outcome open.
            return _Said(QuantityOutcome.UNCLEAR, str(second))
        verdict = _verdict(reply.inventory_set_quantities.user_errors, len(entries))
        return _open_end(verdict) if isinstance(verdict, _Said) else replace(verdict, sent_before=True)
    return _verdict(reply.inventory_set_quantities.user_errors, len(entries))


def _ask_write(session: ShopifySession, variables: dict[str, Any]) -> SetQuantitiesReply:
    return ask(session, INVENTORY_SET_QUANTITIES_MUTATION, variables, shape=SetQuantitiesReply)


def _input(writer: _Writer, entries: Sequence[QuantityToSet]) -> dict[str, Any]:
    return {
        "name": InventoryQuantityName.AVAILABLE.value,
        "reason": writer.reason.value,
        _ENTRIES: [
            {
                "inventoryItemId": _item(entry),
                "locationId": writer.location,
                "quantity": entry.quantity,
                # Named even when it is None: from API version 2026-07 on Shopify wants the field.
                "changeFromQuantity": entry.change_from,
            }
            for entry in entries
        ],
    }


def _verdict(errors: Iterable[WriteError], entries: int) -> _Said | _Named:
    stale: list[int] = []
    refused: dict[int, _Said] = {}
    for error in errors:
        code, place = error.code or "", _place(error.field or (), entries)
        detail = error.message or code
        if code == _STALE:
            stale += range(entries) if place is None else (place,)
        elif place is not None:
            refused[place] = _Said(QuantityOutcome.REFUSED, detail, error.code)
        else:
            open_end = code.startswith(_KEY_IN_USE)
            return _Said(QuantityOutcome.UNCLEAR if open_end else QuantityOutcome.NOT_SENT, detail, error.code)
    if not stale and not refused:
        return _Said(QuantityOutcome.SET)
    return _Named(tuple(place for place in dict.fromkeys(stale) if place not in refused), refused)


def _place(field: Sequence[str], entries: int) -> int | None:
    """Return which entry an error's path names.

    Example:
        >>> _place(("input", "quantities", "3", "quantity"), 5), _place(("input", "reason"), 5)
        (3, None)
    """
    after = field[field.index(_ENTRIES) + 1 :] if _ENTRIES in field else ()
    if not after or not (after[0].isascii() and after[0].isdigit()):
        return None
    place = int(after[0])
    return place if place < entries else None


def _settled(writer: _Writer, stale: dict[int, QuantityToSet]) -> dict[int, _Said]:
    """Read again what the stale entries hold now."""
    if not stale:
        return {}
    try:
        held = get_stock_levels(writer.session, [_item(each) for each in stale.values()], location_id=writer.location)
    except ShopifyError as exc:
        return dict.fromkeys(stale, _Said(QuantityOutcome.UNCLEAR, str(exc), _STALE))
    return {number: _now(entry, held.get(_item(entry))) for number, entry in stale.items()}


def _now(entry: QuantityToSet, held: int | None) -> _Said:
    if held is None:
        return _Said(QuantityOutcome.UNCLEAR, "its quantity changed, and what it holds now did not come", _STALE)
    if held == entry.quantity:
        return _Said(QuantityOutcome.SET)
    if held == entry.change_from:
        return _Said(QuantityOutcome.NOT_SENT, "Shopify refused the write as outdated, and the item still holds the quantity named", _STALE, held)
    if entry.change_from is None:
        return _Said(QuantityOutcome.UNCLEAR, "Shopify refused the write as outdated, and no quantity to replace was named", _STALE, held)
    return _Said(QuantityOutcome.STALE, "its quantity changed since it was read", _STALE, held)


def _item(entry: QuantityToSet) -> str:
    return _normalize_gid(entry.inventory_item_id, "InventoryItem")


__all__ = ["QUANTITIES_PER_WRITE", "ROUNDS_MAX", "set_inventory_quantities"]
