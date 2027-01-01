"""A login that lasts: for a service that keeps one session for as long as it runs.

:func:`~lib_shopify_graphql.login` suits a script: it asks for a token at once, checks it with a query and
sets up the SKU resolver the configuration names, which can create a cache directory.
:func:`open_session` does none of this. It asks for a token when the first query needs one and renews it
by itself. Every function of this library takes either session.
"""

from __future__ import annotations

import threading
import urllib.error
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from ..adapters.constants import DEFAULT_GRAPHQL_TIMEOUT_SECONDS
from ..adapters.shopify_sdk import ShopifyGraphQLClient, ShopifySessionManager, ShopifyTokenProvider
from ..exceptions import AuthenticationError, NoUsableAnswerError, SessionNotActiveError
from ._session import ShopifySession
from ._throttle import ThrottleRetry

if TYPE_CHECKING:
    from ..application.ports import GraphQLClientPort, TokenProviderPort
    from ..models import ShopifyCredentials

#: How long before its end a token is renewed.
TOKEN_MARGIN = timedelta(minutes=5)

#: The HTTP status Shopify answers a query with whose token it no longer takes.
_UNAUTHORIZED = 401

_DEFAULT_RETRY = ThrottleRetry()

#: Stands where the token will be, until the first query fetches one.
_NOT_FETCHED = ""


class LastingSession(ShopifySession):
    """A session that fetches and renews its own token; :func:`open_session` makes it.

    It can be used from several threads: one token request runs at a time, and a query that has to wait
    for it longer than the timeout gives up.
    """

    def __init__(
        self,
        credentials: ShopifyCredentials,
        *,
        timeout: float,
        throttle_retry: ThrottleRetry | None,
        token_provider: TokenProviderPort,
        graphql_client: GraphQLClientPort,
    ) -> None:
        """Keep the login; nothing is sent."""
        super().__init__(
            _credentials=credentials,
            _access_token=_NOT_FETCHED,
            _token_provider=token_provider,
            _session_manager=ShopifySessionManager(),
            _graphql_client=graphql_client,
            _throttle_retry=throttle_retry,
        )
        self._timeout = timeout
        self._token_lock = threading.Lock()
        self._has_token = False
        #: How many logins there were; the number names the token in use.
        self._logins = 0

    def refresh_token(self) -> None:
        """Fetch a new token now, whatever the age of the one in use.

        Raises:
            AuthenticationError: Shopify refused the login.
            NoUsableAnswerError: Another query's login has not finished in time.
        """
        self._ensure_token(refused=self._logins)

    def _send(self, query: str, variables: dict[str, Any] | None) -> dict[str, Any]:
        if not self.is_active:
            raise SessionNotActiveError("Session is not active. Please open a new one.")
        used = self._ensure_token()
        try:
            return self._graphql_client.execute(query, variables)
        except urllib.error.HTTPError as exc:
            if exc.code != _UNAUTHORIZED or self._credentials.access_token:
                raise
        # The token was revoked or ended early. Shopify carried nothing out, so the query is sent once more.
        self._ensure_token(refused=used)
        return self._graphql_client.execute(query, variables)

    def _ensure_token(self, *, refused: int | None = None) -> int:
        """See to a token in use and return the number of its login.

        Args:
            refused: The login whose token is not to be used any more. When another query has logged in
                since, its token serves and no further one is fetched.
        """
        if not self._token_lock.acquire(timeout=self._timeout):
            raise NoUsableAnswerError("another query's Shopify login has not finished", may_have_run=False)
        try:
            if refused is not None and refused == self._logins:
                # Set first: a login that fails must not leave the refused token in use.
                self._has_token = False
            if not self._has_token or self._ends_within(timedelta()):
                self._has_token = False
                self._log_in()
            elif self._ends_within(TOKEN_MARGIN):
                # The token in use still holds, so a login that fails now is tried again by the next query.
                with suppress(AuthenticationError):
                    self._log_in()
            return self._logins
        finally:
            self._token_lock.release()

    def _ends_within(self, margin: timedelta) -> bool:
        end = self._token_expiration
        return end is not None and datetime.now(timezone.utc) >= end - margin

    def _log_in(self) -> None:
        fixed = self._credentials.access_token
        if fixed is None:
            super().refresh_token()
        else:
            self._graphql_client.configure(self._credentials.shop_url, self._credentials.api_version, fixed)
        self._has_token = True
        self._logins += 1


def open_session(
    credentials: ShopifyCredentials,
    *,
    timeout: float = DEFAULT_GRAPHQL_TIMEOUT_SECONDS,
    throttle_retry: ThrottleRetry | None = _DEFAULT_RETRY,
    token_provider: TokenProviderPort | None = None,
    graphql_client: GraphQLClientPort | None = None,
) -> ShopifySession:
    """Open a session that keeps itself logged in, for a service or a long job.

    Nothing is sent and nothing is written to disk. The first query fetches the token; it is renewed five
    minutes before its end, and once more when Shopify no longer takes it. The session has no SKU resolver:
    pass one to the functions that take a SKU.

    Args:
        credentials: The store and the app's login, or a fixed access token.
        timeout: Seconds one request may take, and a query waits for a login another one has begun.
        throttle_retry: What to do when Shopify asks for patience; None hands its refusal back at once.
        token_provider: Fetches the token; the library's own by default.
        graphql_client: Sends the queries; the library's own by default. One client serves one session.

    Returns:
        The session, for every function of this library.

    Raises:
        AuthenticationError: The credentials hold neither an access token nor an app's id and secret.
        ValueError: The timeout is no usable number of seconds.

    Example:
        >>> from lib_shopify_graphql import ShopifyCredentials, open_session
        >>> session = open_session(ShopifyCredentials(shop_url="test-shop.myshopify.com", access_token="a-token"))
        >>> session.is_active
        True
    """
    if not credentials.access_token and not (credentials.client_id and credentials.client_secret):
        raise AuthenticationError("Either access_token OR (client_id + client_secret) must be provided", shop_url=credentials.shop_url)
    own_provider = ShopifyTokenProvider(timeout=timeout)
    return LastingSession(
        credentials,
        timeout=timeout,
        throttle_retry=throttle_retry,
        token_provider=own_provider if token_provider is None else token_provider,
        graphql_client=ShopifyGraphQLClient(timeout=timeout) if graphql_client is None else graphql_client,
    )


__all__ = ["TOKEN_MARGIN", "LastingSession", "open_session"]
