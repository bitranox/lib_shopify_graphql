"""Shopify adapter implementing application ports.

This module provides concrete implementations of the application
layer ports using direct HTTP requests to Shopify's APIs.

Classes:
    - :class:`ShopifyTokenProvider`: OAuth token provider.
    - :class:`ShopifyGraphQLClient`: GraphQL query executor.
    - :class:`ShopifySessionManager`: Session lifecycle manager.
"""

from __future__ import annotations

import logging
import math
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, NoReturn, TypeVar

import pydantic_core

from ..exceptions import AuthenticationError, GraphQLTimeoutError, SessionNotActiveError
from .constants import DEFAULT_GRAPHQL_TIMEOUT_SECONDS, DEFAULT_TOKEN_EXPIRES_IN_SECONDS, DEFAULT_TOKEN_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: Largest timeout accepted, in whole seconds. Windows keeps a socket timeout as 2**31 - 1
#: milliseconds and fails a larger one only when the socket is used, far from the bad value;
#: one portable cap keeps the refusal identical on every platform.
_MAX_TIMEOUT_SECONDS = 2147483
#: How much of a refused login's answer the log and the error show.
_ERROR_BODY_MAX = 500
_TIMEOUT_RANGE_MESSAGE = f"timeout must be a finite number of seconds greater than 0 and at most {_MAX_TIMEOUT_SECONDS}"


def _validate_timeout(timeout: object) -> float:
    """Return ``timeout`` as float seconds, refusing a value that cannot bound a request.

    Args:
        timeout: Candidate timeout in seconds.

    Returns:
        The timeout as a float.

    Raises:
        TypeError: ``timeout`` is not an int or float (a bool is refused too).
        ValueError: ``timeout`` is not finite, not above 0, or above 2147483 seconds.

    Examples:
        >>> _validate_timeout(5)
        5.0
        >>> _validate_timeout(0)
        Traceback (most recent call last):
        ...
        ValueError: timeout must be a finite number of seconds greater than 0 and at most 2147483
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError("timeout must be a number of seconds")
    # An int too large for a float would make float() itself raise OverflowError.
    if isinstance(timeout, int) and timeout > _MAX_TIMEOUT_SECONDS:
        raise ValueError(_TIMEOUT_RANGE_MESSAGE)
    seconds = float(timeout)
    if not (math.isfinite(seconds) and 0 < seconds <= _MAX_TIMEOUT_SECONDS):
        raise ValueError(_TIMEOUT_RANGE_MESSAGE)
    return seconds


def _timed_out(exc: BaseException) -> bool:
    """Whether ``exc`` reports that a deadline or a socket timeout expired.

    The caller's deadline and the worker's socket timeout have the same length, so either can
    end a request first. A socket timeout reaches the caller as ``TimeoutError`` from a read,
    but urllib wraps one during connect or the TLS handshake in a ``URLError``.

    Examples:
        >>> _timed_out(urllib.error.URLError(TimeoutError("The handshake operation timed out")))
        True
        >>> _timed_out(urllib.error.URLError("Name or service not known"))
        False
    """
    if isinstance(exc, (FuturesTimeoutError, TimeoutError)):
        return True
    return isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError)


def _call_with_deadline(work: Callable[[], _T], timeout: float) -> _T:
    """Run ``work`` on a worker thread; give the caller control back after ``timeout`` seconds.

    A socket timeout alone does not bound a request: it applies to each blocking operation
    (connect, TLS handshake, every read), so a peer that sends one byte now and then keeps a
    request alive indefinitely. This deadline bounds the caller's wait instead.

    The worker is never waited for. On a timeout it may run on in the background until the
    peer closes or its socket's own timeout ends it; at interpreter exit Python joins it.

    Args:
        work: Blocking call to run.
        timeout: Seconds the caller waits for ``work``.

    Returns:
        Whatever ``work`` returned.

    Raises:
        concurrent.futures.TimeoutError: ``work`` did not finish within ``timeout``.
        Exception: Whatever ``work`` raised.
    """
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lib_shopify_graphql-http")
    try:
        future = executor.submit(work)
        return future.result(timeout=timeout)
    finally:
        # wait=True (what a ``with`` block does) would block right here until the worker
        # finished, which is exactly the wait the deadline exists to cut short.
        executor.shutdown(wait=False, cancel_futures=True)


class _TokenEndpointHTTPError(Exception):
    """The token endpoint answered with an HTTP error status; carries its status and body.

    The body is read on the worker thread, inside the deadline, so a peer that trickles an
    error body cannot hold the caller either.
    """

    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


class ShopifyTokenProvider:
    """OAuth token provider using Shopify's token endpoint.

    Implements :class:`~lib_shopify_graphql.application.ports.TokenProviderPort`.

    Attributes:
        timeout: Seconds :meth:`obtain_token` waits for the whole token request before it
            raises :class:`~lib_shopify_graphql.exceptions.AuthenticationError`.

    Example:
        >>> ShopifyTokenProvider().timeout
        30.0
        >>> ShopifyTokenProvider(timeout=5).timeout
        5.0
    """

    def __init__(self, timeout: float = DEFAULT_TOKEN_TIMEOUT_SECONDS) -> None:
        """Initialize the token provider.

        Args:
            timeout: Seconds the caller waits for the whole token request: connecting, the
                TLS handshake, sending and reading the reply together. Defaults to
                DEFAULT_TOKEN_TIMEOUT_SECONDS (30 seconds). A request still running when it
                expires is left to finish in the background (see :meth:`obtain_token`).

        Raises:
            TypeError: ``timeout`` is not an int or float.
            ValueError: ``timeout`` is not finite, not above 0, or above 2147483 seconds.
        """
        self.timeout: float = _validate_timeout(timeout)

    def obtain_token(
        self,
        shop_url: str,
        client_id: str,
        client_secret: str,
    ) -> tuple[str, datetime]:
        """Obtain an access token using client credentials grant.

        Args:
            shop_url: Shopify store URL (e.g., 'mystore.myshopify.com').
            client_id: OAuth client ID from Dev Dashboard.
            client_secret: OAuth client secret from Dev Dashboard.

        Returns:
            Tuple of (access_token, expiration_datetime).

        Raises:
            AuthenticationError: If the token request fails, or gets no complete answer within
                :attr:`timeout` seconds. The request then runs on in a background thread
                until the peer closes or its socket's own timeout ends it.
        """
        request = self._build_token_request(shop_url, client_id, client_secret)
        try:
            result = _call_with_deadline(lambda: self._fetch_token_response(request), self.timeout)
            return self._parse_token_response(result, shop_url)
        except _TokenEndpointHTTPError as exc:
            self._handle_token_error(exc, shop_url)
        except (FuturesTimeoutError, TimeoutError, urllib.error.URLError) as exc:
            # concurrent.futures.TimeoutError is the builtin TimeoutError only from Python 3.11.
            if not _timed_out(exc):
                raise AuthenticationError(f"Failed to obtain access token: {exc}", shop_url=shop_url) from exc
            raise AuthenticationError(
                f"Failed to obtain access token: no complete answer within {self.timeout} seconds",
                shop_url=shop_url,
            ) from exc
        except Exception as exc:
            raise AuthenticationError(f"Failed to obtain access token: {exc}", shop_url=shop_url) from exc

    def _fetch_token_response(self, request: urllib.request.Request) -> dict[str, Any]:
        """Send the token request and parse its JSON reply; runs on the worker thread.

        Raises:
            _TokenEndpointHTTPError: The endpoint answered with an HTTP error status.
        """
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - URL is built from a validated .myshopify.com shop_url (see bandit B310 skip)
                return pydantic_core.from_json(response.read())
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise _TokenEndpointHTTPError(exc.code, body) from exc

    def _build_token_request(
        self,
        shop_url: str,
        client_id: str,
        client_secret: str,
    ) -> urllib.request.Request:
        """Build HTTP request for token endpoint."""
        url = f"https://{shop_url}/admin/oauth/access_token"
        data = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
            }
        ).encode("utf-8")
        return urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )

    def _parse_token_response(
        self,
        result: dict[str, Any],
        shop_url: str,
    ) -> tuple[str, datetime]:
        """Parse token response and return access token with expiration."""
        access_token = result.get("access_token")
        if not access_token:
            raise AuthenticationError("No access token in response", shop_url=shop_url)
        expires_in = result.get("expires_in", DEFAULT_TOKEN_EXPIRES_IN_SECONDS)
        expiration = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        scopes = result.get("scope", "")
        logger.info("Obtained access token for shop '%s' (expires_in=%ss, scopes='%s')", shop_url, expires_in, scopes)
        return access_token, expiration

    def _handle_token_error(
        self,
        exc: _TokenEndpointHTTPError,
        shop_url: str,
    ) -> NoReturn:
        """Handle HTTP errors from token request. Always raises."""
        # A refused login can be answered with a whole web page.
        body = exc.body if len(exc.body) <= _ERROR_BODY_MAX else f"{exc.body[:_ERROR_BODY_MAX]}..."
        logger.error(
            "Failed to obtain access token",
            extra={"shop_url": shop_url, "status": exc.status, "body": body},
        )
        raise AuthenticationError(
            f"Failed to obtain access token: HTTP {exc.status} - {body}",
            shop_url=shop_url,
        ) from exc


class ShopifyGraphQLClient:
    """GraphQL client using direct HTTP requests.

    Implements :class:`~lib_shopify_graphql.application.ports.GraphQLClientPort`.

    Uses direct HTTP requests to ensure proper header handling
    with client credentials grant.

    Attributes:
        timeout: Seconds :meth:`execute` waits for the whole request before it raises
            GraphQLTimeoutError, or None for no timeout. Defaults to
            DEFAULT_GRAPHQL_TIMEOUT_SECONDS.
        _endpoint: GraphQL endpoint URL (set via configure).
        _access_token: Access token for authentication (set via configure).

    Example:
        >>> client = ShopifyGraphQLClient(timeout=60.0)  # doctest: +SKIP
        >>> client.configure("mystore.myshopify.com", "2026-01", "token")  # doctest: +SKIP
        >>> result = client.execute("{ shop { name } }")  # doctest: +SKIP
    """

    def __init__(self, timeout: float = DEFAULT_GRAPHQL_TIMEOUT_SECONDS) -> None:
        """Initialize the GraphQL client.

        Args:
            timeout: Seconds the caller waits for the whole request: connecting, the TLS
                handshake, sending and reading the reply together. Set to 0 or None to
                disable. Defaults to DEFAULT_GRAPHQL_TIMEOUT_SECONDS (30 seconds). A query
                still running when it expires is left to finish in the background (see
                :meth:`execute`).
        """
        # Normalize: 0 or negative values mean "no timeout"
        self.timeout: float | None = timeout if timeout and timeout > 0 else None
        self._endpoint: str | None = None
        self._access_token: str | None = None

    def _get_effective_timeout(self) -> float | None:
        """Get the effective timeout value (None if disabled)."""
        return self.timeout

    def configure(self, shop_url: str, api_version: str, access_token: str) -> None:
        """Configure the GraphQL client with endpoint and credentials.

        Args:
            shop_url: Shopify store URL.
            api_version: Shopify API version.
            access_token: Access token for authentication.
        """
        self._endpoint = f"https://{shop_url}/admin/api/{api_version}/graphql.json"
        self._access_token = access_token

    def execute(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a GraphQL query and return the parsed response.

        Args:
            query: GraphQL query string.
            variables: Optional query variables.

        Returns:
            Parsed JSON response as a dictionary.

        Raises:
            GraphQLTimeoutError: If no complete answer arrives within the configured timeout.
                The query thread is not waited for: it may run on in the background until
                the peer closes or its socket's own timeout ends it.
            SessionNotActiveError: If client is not configured.
        """
        if not self._endpoint or not self._access_token:
            raise SessionNotActiveError("GraphQL client not configured. Call login() first.")

        if self._get_effective_timeout() is None:
            return self._execute_query(query, variables)

        return self._execute_with_timeout(query, variables)

    def _execute_query(
        self,
        query: str,
        variables: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Execute query via direct HTTP request.

        Note: Caller must ensure client is configured (endpoint and token set).
        """
        # These are guaranteed non-None when called from execute()
        endpoint: str = self._endpoint  # type: ignore[assignment]
        access_token: str = self._access_token  # type: ignore[assignment]

        payload: dict[str, Any] = {"query": query}
        if variables:
            payload["variables"] = variables

        data = pydantic_core.to_json(payload, inf_nan_mode="null")
        request = urllib.request.Request(  # noqa: S310 - URL is built from a validated .myshopify.com shop_url (see bandit B310 skip)
            endpoint,
            data=data,
            headers={
                "Content-Type": "application/json",
                "X-Shopify-Access-Token": access_token,
            },
            method="POST",
        )

        with urllib.request.urlopen(request, timeout=self._get_effective_timeout()) as response:  # noqa: S310 - URL is built from a validated .myshopify.com shop_url (see bandit B310 skip)
            return pydantic_core.from_json(response.read())

    def _execute_with_timeout(
        self,
        query: str,
        variables: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Execute the query and give the caller control back after :attr:`timeout` seconds.

        On a timeout the query thread is not waited for: it may run on in the background
        until the peer closes or its socket's own timeout ends it.

        Raises:
            GraphQLTimeoutError: No complete answer arrived within :attr:`timeout` seconds.
        """
        # self.timeout is guaranteed to be a positive float when this method is called
        timeout_value: float = self.timeout  # type: ignore[assignment]
        try:
            return _call_with_deadline(lambda: self._execute_query(query, variables), timeout_value)
        except (FuturesTimeoutError, TimeoutError, urllib.error.URLError) as exc:
            if not _timed_out(exc):
                raise
            logger.warning("GraphQL query timed out after %ss, query_preview='%s...'", timeout_value, query[:100])
            raise GraphQLTimeoutError(
                f"GraphQL query timed out after {timeout_value} seconds",
                timeout=timeout_value,
                query=query,
            ) from exc


@dataclass(frozen=True)
class SessionInfo:
    """Lightweight session information container.

    Replaces the external shopify.Session dependency with a simple dataclass.

    Attributes:
        shop_url: Shopify store URL.
        api_version: Shopify API version.
        access_token: OAuth access token.
    """

    shop_url: str
    api_version: str
    access_token: str = field(repr=False)


class ShopifySessionManager:
    """Session manager for Shopify API.

    Implements :class:`~lib_shopify_graphql.application.ports.SessionManagerPort`.

    This is a lightweight implementation that doesn't depend on
    external libraries. Sessions are simple dataclasses containing
    the necessary authentication information.
    """

    def __init__(self) -> None:
        """Initialize the session manager."""
        self._active_session: SessionInfo | None = None

    def create_session(
        self,
        shop_url: str,
        api_version: str,
        access_token: str,
    ) -> SessionInfo:
        """Create a new Shopify API session.

        Args:
            shop_url: Shopify store URL.
            api_version: Shopify API version (format: YYYY-MM).
            access_token: OAuth access token.

        Returns:
            SessionInfo object containing session data.
        """
        return SessionInfo(
            shop_url=shop_url,
            api_version=api_version,
            access_token=access_token,
        )

    def activate_session(self, session: Any) -> None:
        """Activate a session for API calls.

        Args:
            session: SessionInfo object to activate.
        """
        if isinstance(session, SessionInfo):
            self._active_session = session

    def clear_session(self) -> None:
        """Clear/deactivate the current session."""
        self._active_session = None


__all__ = [
    "SessionInfo",
    "ShopifyGraphQLClient",
    "ShopifySessionManager",
    "ShopifyTokenProvider",
]
