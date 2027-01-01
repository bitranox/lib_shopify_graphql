"""Stand-ins for the token provider and the GraphQL client, the two seams ``open_session`` takes.

``Tokens`` hands out numbered tokens or raises; ``Client`` records every request and answers or raises
in turn. The library's own code runs as in production, and Shopify is never contacted.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from lib_shopify_graphql import ShopifyCredentials, ShopifySession, ThrottleRetry, open_session

if TYPE_CHECKING:
    from lib_shopify_graphql.application.ports import GraphQLClientPort, TokenProviderPort

#: The longest a held token request waits; a test that forgets to release it still ends.
HELD_MAX_S = 10.0

THROTTLED: dict[str, Any] = {"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}]}


@dataclass
class Tokens:
    """Hands out numbered tokens; while ``held`` is an event not set, a request waits for it."""

    lifetime: timedelta = timedelta(hours=24)
    failure: Exception | None = None
    held: threading.Event | None = None
    waiting: threading.Event = field(default_factory=threading.Event)
    asked: int = 0

    def obtain_token(self, shop_url: str, client_id: str, client_secret: str) -> tuple[str, datetime]:
        """Return the next token."""
        self.asked += 1
        if self.held is not None:
            self.waiting.set()
            self.held.wait(HELD_MAX_S)
        if self.failure is not None:
            raise self.failure
        return f"token-{self.asked}", datetime.now(timezone.utc) + self.lifetime


@dataclass
class Client:
    """Answers or raises in turn, and records each request with the token it was sent under."""

    answers: list[dict[str, Any] | Exception] = field(default_factory=list[dict[str, Any] | Exception])
    configured: list[tuple[str, str, str]] = field(default_factory=list[tuple[str, str, str]])
    sent: list[tuple[str, dict[str, Any], str]] = field(default_factory=list[tuple[str, dict[str, Any], str]])

    def configure(self, shop_url: str, api_version: str, access_token: str) -> None:
        """Record the login."""
        self.configured.append((shop_url, api_version, access_token))

    def execute(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return or raise the next answer."""
        self.sent.append((query, variables or {}, self.configured[-1][2]))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def app_login() -> ShopifyCredentials:
    """Return the login of an app that gets its tokens by client credentials."""
    return ShopifyCredentials(shop_url="test-shop.myshopify.com", client_id="an-id", client_secret="not-a-secret")  # noqa: S106 - a made-up value


def session_on(client: Client, *, pauses: list[float] | None = None) -> ShopifySession:
    """Open a session on ``client``; a throttled query is asked again at once, each pause recorded."""
    waited = pauses if pauses is not None else []
    return open_session(
        app_login(), throttle_retry=ThrottleRetry(sleep=waited.append), token_provider=Tokens(), graphql_client=client
    )


if TYPE_CHECKING:
    _tokens: type[TokenProviderPort] = Tokens
    _client: type[GraphQLClientPort] = Client

__all__ = ["HELD_MAX_S", "THROTTLED", "Client", "Tokens", "app_login", "session_on"]
