"""Asking Shopify: one reply in the shape asked for, or one kind of failure; and page after page."""

from __future__ import annotations

import http.client
import socket
import urllib.error
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel, ValidationError

from ..adapters.parsers._reply import PagePosition, ReplyPart
from ..exceptions import AuthenticationError, GraphQLError, GraphQLTimeoutError, NoUsableAnswerError, SessionNotActiveError, ShopifyError
from ._common import _check_graphql_errors
from ._throttle import before_it_began, holds_result

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from ._session import ShopifySession

ReplyT = TypeVar("ReplyT", bound=ReplyPart)
PageT = TypeVar("PageT")

#: What a request can fail with besides this library's own errors. A reply that is no JSON is a ValueError.
_FAILURES = (OSError, http.client.HTTPException, ValueError)

#: Said in place of a ValueError's own words, which can quote the value: a header's token, or the reply.
_UNREADABLE = "the reply is no readable JSON, or the request could not be written"

#: The status Shopify answers a query with whose token it does not take.
_UNAUTHORIZED = 401
_CALLERS_FAULT = range(400, 500)
#: The one 4xx after which the request may still have been carried out.
_REQUEST_TIMEOUT = 408


class _ErrorPlace(BaseModel):
    line: int = 0
    column: int = 0


class _ErrorPart(BaseModel):
    message: str = "Unknown error"
    locations: tuple[_ErrorPlace, ...] | None = None
    path: tuple[str | int, ...] | None = None
    extensions: dict[str, Any] | None = None


class _Envelope(BaseModel):
    """What every reply is wrapped in."""

    data: dict[str, Any] | None = None
    errors: tuple[_ErrorPart, ...] | None = None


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
    refused_login = False
    try:
        envelope = _Envelope.model_validate(session.execute_graphql(query, variables))
        if envelope.errors:
            errors = {"errors": [error.model_dump() for error in envelope.errors]}
            _check_graphql_errors(errors, query, beside_result=holds_result(envelope.data))
        if envelope.data is not None:
            return shape.model_validate(envelope.data)
        problem, may_have_run = "Shopify's reply holds no data", True
    except ShopifyError:
        raise
    except ValidationError as exc:
        problem, may_have_run = f"Shopify's reply is not the shape asked for: {exc.error_count()} problem(s)", True
    except _FAILURES as exc:
        refused_login = isinstance(exc, urllib.error.HTTPError) and exc.code == _UNAUTHORIZED
        words = _UNREADABLE if isinstance(exc, ValueError) else str(exc)
        problem, may_have_run = f"{type(exc).__name__}: {words}", _transport_may_have_run(exc)
    if refused_login:
        raise AuthenticationError(f"Shopify refused the login: {problem}", shop_url=session.info.shop_url)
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
        # A result beside the errors shows that Shopify began, whatever the errors say.
        return (
            failure.beside_result
            or not failure.errors
            or not all(before_it_began((error.extensions or {}).get("code"), error.path) for error in failure.errors)
        )
    # A timeout leaves it open; a refused login or a closed session sent nothing.
    return isinstance(failure, GraphQLTimeoutError)


def pages(fetch: Callable[[str | None], PageT], *, position: Callable[[PageT], PagePosition]) -> Iterator[PageT]:
    """Yield one page after the other.

    Args:
        fetch: Reads the page after a cursor; None asks for the first.
        position: Where a page says what follows it.

    Raises:
        NoUsableAnswerError: A page says another one follows, and does not say how to reach it or
            leads back to one already read.
    """
    after: str | None = None
    # Brent's way to find a cycle: one remembered cursor, moved on at every power of two.
    remembered: str | None = None
    number = 0
    while True:
        page = fetch(after)
        number += 1
        yield page
        at = position(page)
        if not at.has_next_page:
            return
        if at.end_cursor is None or at.end_cursor in {after, remembered}:
            raise NoUsableAnswerError("Shopify's list names no way to its next page", may_have_run=False)
        after = at.end_cursor
        if number & (number - 1) == 0:
            remembered = after


def _transport_may_have_run(failure: Exception) -> bool:
    if isinstance(failure, urllib.error.HTTPError):
        return failure.code not in _CALLERS_FAULT or failure.code == _REQUEST_TIMEOUT
    if isinstance(failure, urllib.error.URLError):
        return not isinstance(failure.reason, (ConnectionRefusedError, socket.gaierror))
    return True


__all__ = ["ask", "may_have_run", "pages"]
