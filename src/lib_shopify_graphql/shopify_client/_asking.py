"""Asking Shopify: one reply in the shape asked for, or one kind of failure; and page after page."""

from __future__ import annotations

import http.client
import socket
import urllib.error
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import ValidationError

from ..adapters.parsers._reply import PagePosition, ReplyPart
from ..exceptions import GraphQLError, GraphQLTimeoutError, NoUsableAnswerError, SessionNotActiveError, ShopifyError
from ._common import _check_graphql_errors
from ._throttle import THROTTLED

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from ._session import ShopifySession

ReplyT = TypeVar("ReplyT", bound=ReplyPart)
PageT = TypeVar("PageT")

#: What a request can fail with besides this library's own errors. A reply that is no JSON is a ValueError.
_FAILURES = (OSError, http.client.HTTPException, ValueError)

#: The errors that say Shopify did not begin with the request; after any other one nobody can say.
_NOT_BEGUN = frozenset({THROTTLED, "ACCESS_DENIED", "MAX_COST_EXCEEDED", "SHOP_INACTIVE"})

_CALLERS_FAULT = range(400, 500)
#: The one 4xx after which the request may still have been carried out.
_REQUEST_TIMEOUT = 408


def ask(session: ShopifySession, query: str, variables: dict[str, Any], *, shape: type[ReplyT]) -> ReplyT:
    """Send a query and return its reply.

    Raises:
        SessionNotActiveError: The session is closed.
        AuthenticationError: Shopify refused the login.
        GraphQLTimeoutError: No complete answer came in time.
        GraphQLError: Shopify answered an error.
        NoUsableAnswerError: Shopify could not be reached, or its reply is not the shape asked for.
    """
    if not session.is_active:
        raise SessionNotActiveError("Session is not active. Please login first.")
    # Raised after the try statement: the caught error can quote the reply, and a reply can name a buyer.
    try:
        raw = session.execute_graphql(query, variables)
        errors: list[object] = raw["errors"] if isinstance(raw.get("errors"), list) else []
        if "errors" not in raw or (errors == raw["errors"] and all(isinstance(each, dict) for each in errors)):
            _check_graphql_errors(raw, query)
            if raw.get("data") is not None:
                return shape.model_validate(raw["data"])
        problem, may_have_run = "Shopify's reply holds no data", True
    except ShopifyError:
        raise
    except ValidationError as exc:
        problem, may_have_run = f"Shopify's reply is not the shape asked for: {exc.error_count()} problem(s)", True
    except _FAILURES as exc:
        problem, may_have_run = f"{type(exc).__name__}: {exc}", _transport_may_have_run(exc)
    raise NoUsableAnswerError(problem, may_have_run=may_have_run)


def may_have_run(failure: ShopifyError) -> bool:
    """Tell whether Shopify may have carried out the request that failed this way.

    Example:
        >>> from lib_shopify_graphql import AuthenticationError, GraphQLTimeoutError
        >>> may_have_run(AuthenticationError("refused")), may_have_run(GraphQLTimeoutError("late", timeout=3))
        (False, True)
    """
    if isinstance(failure, NoUsableAnswerError):
        return failure.may_have_run
    if isinstance(failure, GraphQLError):
        codes = [(error.extensions or {}).get("code") for error in failure.errors]
        return not codes or not all(code in _NOT_BEGUN for code in codes)
    # A timeout leaves it open; a refused login or a closed session sent nothing.
    return isinstance(failure, GraphQLTimeoutError)


def pages(fetch: Callable[[str | None], PageT], *, position: Callable[[PageT], PagePosition]) -> Iterator[PageT]:
    """Yield one page after the other.

    Args:
        fetch: Reads the page after a cursor; None asks for the first.
        position: Where a page says what follows it.

    Raises:
        NoUsableAnswerError: A page says another one follows, and does not say how to reach it.
    """
    after: str | None = None
    while True:
        page = fetch(after)
        yield page
        at = position(page)
        if not at.has_next_page:
            return
        if at.end_cursor is None or at.end_cursor == after:
            raise NoUsableAnswerError("Shopify's list names no way to its next page", may_have_run=False)
        after = at.end_cursor


def _transport_may_have_run(failure: Exception) -> bool:
    if isinstance(failure, urllib.error.HTTPError):
        return failure.code not in _CALLERS_FAULT or failure.code == _REQUEST_TIMEOUT
    if isinstance(failure, urllib.error.URLError):
        return not isinstance(failure.reason, (ConnectionRefusedError, socket.gaierror))
    return True


__all__ = ["ask", "may_have_run", "pages"]
