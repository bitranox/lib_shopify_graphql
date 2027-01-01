"""The lasting login: when a token is fetched, and what happens when Shopify asks for patience."""

from __future__ import annotations

import threading
import time
import urllib.error
from datetime import datetime, timedelta
from email.message import Message
from typing import TYPE_CHECKING, Any

import pytest
from shopify_stand_ins import THROTTLED, Client, Tokens, app_login, session_on

from lib_shopify_graphql import (
    AuthenticationError,
    NoUsableAnswerError,
    SessionNotActiveError,
    ShopifyCredentials,
    ThrottleRetry,
    login,
    logout,
    open_session,
)
from lib_shopify_graphql.adapters import CachedTokenProvider, JsonFileCacheAdapter
from lib_shopify_graphql.composition import create_sku_resolver
from lib_shopify_graphql.shopify_client._lasting import LastingSession

if TYPE_CHECKING:
    from pathlib import Path

ANSWER: dict[str, Any] = {"data": {"shop": {"name": "Test"}}}
QUERY = "{ shop { name } }"


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://test-shop.myshopify.com", code, "refused", Message(), None)


@pytest.mark.os_agnostic
def test_opening_sends_nothing_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    tokens, client = Tokens(), Client()
    session = open_session(app_login(), token_provider=tokens, graphql_client=client)
    assert (tokens.asked, client.sent, session.is_active) == (0, [], True)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.os_agnostic
def test_one_token_serves_many_queries() -> None:
    tokens, client = Tokens(), Client([ANSWER, ANSWER])
    session = open_session(app_login(), token_provider=tokens, graphql_client=client)
    assert [session.execute_graphql(QUERY), session.execute_graphql(QUERY)] == [ANSWER, ANSWER]
    assert tokens.asked == 1


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("minutes", "asked"), [(4, 2), (6, 1)])
def test_a_token_is_renewed_five_minutes_before_its_end(minutes: int, asked: int) -> None:
    tokens, client = Tokens(lifetime=timedelta(minutes=minutes)), Client([ANSWER, ANSWER])
    session = open_session(app_login(), token_provider=tokens, graphql_client=client)
    session.execute_graphql(QUERY)
    session.execute_graphql(QUERY)
    assert tokens.asked == asked


@pytest.mark.os_agnostic
def test_a_token_shopify_no_longer_takes_is_renewed_once() -> None:
    client = Client([http_error(401), ANSWER])
    session = open_session(app_login(), token_provider=Tokens(), graphql_client=client)
    assert session.execute_graphql(QUERY) == ANSWER
    assert [token for _query, _variables, token in client.sent] == ["token-1", "token-2"]


@pytest.mark.os_agnostic
def test_a_second_401_and_any_other_refusal_reach_the_caller() -> None:
    for answers in ([http_error(401), http_error(401)], [http_error(403)]):
        client = Client(list(answers))
        session = open_session(app_login(), token_provider=Tokens(), graphql_client=client)
        with pytest.raises(urllib.error.HTTPError):
            session.execute_graphql(QUERY)
        assert client.answers == []


@pytest.mark.os_agnostic
def test_a_failed_login_is_tried_anew_by_the_next_query() -> None:
    tokens, client = Tokens(failure=AuthenticationError("refused")), Client([ANSWER])
    session = open_session(app_login(), token_provider=tokens, graphql_client=client)
    with pytest.raises(AuthenticationError, match="refused"):
        session.execute_graphql(QUERY)
    tokens.failure = None
    assert session.execute_graphql(QUERY) == ANSWER


@pytest.mark.os_agnostic
def test_a_failed_renewal_does_not_fall_back_to_the_refused_token() -> None:
    tokens, client = Tokens(), Client([ANSWER, http_error(401), ANSWER])
    session = open_session(app_login(), token_provider=tokens, graphql_client=client)
    session.execute_graphql(QUERY)
    tokens.failure = AuthenticationError("refused")
    with pytest.raises(AuthenticationError):
        session.execute_graphql(QUERY)
    tokens.failure = None
    session.execute_graphql(QUERY)
    assert client.sent[-1][2] == "token-3"


@pytest.mark.os_agnostic
def test_a_token_still_valid_serves_while_its_early_renewal_fails() -> None:
    tokens, client = Tokens(lifetime=timedelta(minutes=4)), Client([ANSWER] * 3)
    session = _Impatient(app_login(), timeout=1, throttle_retry=None, token_provider=tokens, graphql_client=client)
    session.execute_graphql(QUERY)
    tokens.failure = AuthenticationError("no answer")
    session.execute_graphql(QUERY)
    tokens.failure = None
    session.execute_graphql(QUERY)
    assert [token for _query, _variables, token in client.sent] == ["token-1", "token-1", "token-3"]


@pytest.mark.os_agnostic
def test_a_failed_early_renewal_is_not_tried_again_at_once() -> None:
    tokens, client = Tokens(lifetime=timedelta(minutes=4)), Client([ANSWER] * 3)
    session = open_session(app_login(), token_provider=tokens, graphql_client=client)
    session.execute_graphql(QUERY)
    tokens.failure = AuthenticationError("no answer")
    session.execute_graphql(QUERY)
    session.execute_graphql(QUERY)
    assert tokens.asked == 2


class _SlowToFail(Tokens):
    """Takes longer to fail than the pause after a failure lasts."""

    def obtain_token(self, shop_url: str, client_id: str, client_secret: str) -> tuple[str, datetime]:
        if self.failure is not None:
            time.sleep(1.2 * _BRIEF.total_seconds())
        return super().obtain_token(shop_url, client_id, client_secret)


@pytest.mark.os_agnostic
def test_a_renewal_that_hangs_until_it_fails_is_followed_by_the_whole_pause() -> None:
    tokens, client = _SlowToFail(lifetime=timedelta(minutes=4)), Client([ANSWER] * 3)
    session = _Brief(app_login(), timeout=1, throttle_retry=None, token_provider=tokens, graphql_client=client)
    session.execute_graphql(QUERY)
    tokens.failure = AuthenticationError("no answer")
    session.execute_graphql(QUERY)
    session.execute_graphql(QUERY)
    assert tokens.asked == 2


@pytest.mark.os_agnostic
def test_no_query_waits_for_an_early_renewal_another_one_makes() -> None:
    tokens, client = Tokens(lifetime=timedelta(minutes=4)), Client([ANSWER] * 3)
    session = open_session(app_login(), timeout=0.05, token_provider=tokens, graphql_client=client)
    session.execute_graphql(QUERY)
    tokens.held = threading.Event()
    renewing = threading.Thread(target=session.execute_graphql, args=(QUERY,))
    renewing.start()
    try:
        assert tokens.waiting.wait(5)
        assert session.execute_graphql(QUERY) == ANSWER
        assert client.sent[-1][2] == "token-1"
    finally:
        tokens.held.set()
        renewing.join(5)
    assert client.sent[-1][2] == "token-2"


@pytest.mark.os_agnostic
def test_a_renewal_asked_for_by_hand_keeps_the_token_when_it_fails() -> None:
    tokens, client = Tokens(), Client([ANSWER] * 3)
    session = open_session(app_login(), token_provider=tokens, graphql_client=client)
    session.execute_graphql(QUERY)
    tokens.failure = AuthenticationError("no answer")
    with pytest.raises(AuthenticationError, match="no answer"):
        session.refresh_token()
    session.execute_graphql(QUERY)
    tokens.failure = None
    session.refresh_token()
    session.execute_graphql(QUERY)
    assert [token for _query, _variables, token in client.sent] == ["token-1", "token-1", "token-3"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("by_hand", [False, True])
def test_a_token_not_wanted_any_more_is_not_taken_from_the_cache_again(tmp_path: Path, *, by_hand: bool) -> None:
    provider = CachedTokenProvider(JsonFileCacheAdapter(tmp_path / "tokens.json"), Tokens())
    client = Client([ANSWER, ANSWER] if by_hand else [ANSWER, http_error(401), ANSWER])
    session = open_session(app_login(), token_provider=provider, graphql_client=client)
    session.execute_graphql(QUERY)
    if by_hand:
        session.refresh_token()
    session.execute_graphql(QUERY)
    assert client.sent[-1][2] == "token-2"


@pytest.mark.os_agnostic
def test_a_sku_resolver_logs_in_through_the_session(tmp_path: Path) -> None:
    node = {"id": "gid://shopify/ProductVariant/1", "sku": "ABC-1", "product": {"id": "gid://shopify/Product/7"}}
    client = Client([http_error(401), {"data": {"productVariants": {"edges": [{"node": node}]}}}])
    session = open_session(app_login(), token_provider=Tokens(), graphql_client=client)
    resolver = create_sku_resolver(cache_path=tmp_path / "skus.json", graphql_client=session.graphql_client)
    assert resolver.resolve("ABC-1", "test-shop.myshopify.com") == "gid://shopify/ProductVariant/1"
    with pytest.raises(TypeError):
        session.graphql_client.configure("other.myshopify.com", "2026-01", "t")


@pytest.mark.os_agnostic
def test_no_secret_shows_in_a_repr() -> None:
    session = open_session(
        ShopifyCredentials(shop_url="test-shop.myshopify.com", client_id="an-id", client_secret="hidden-secret"),
        token_provider=Tokens(),
    )
    session.refresh_token()
    shown = repr(session) + str(session.get_credentials()) + repr(session.get_raw_session())
    assert "test-shop" in shown
    assert not [secret for secret in ("hidden-secret", "token-1") if secret in shown]


@pytest.mark.os_agnostic
def test_blanks_around_a_token_are_taken_off() -> None:
    credentials = ShopifyCredentials(shop_url="test-shop.myshopify.com", access_token=" a-token \t")
    assert credentials.access_token == "a-token"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("token", [" ", "shpat_abc\n", "shpat abc", "shpat_\u00e4"])
def test_a_token_no_header_can_hold_is_refused_without_being_quoted(token: str) -> None:
    with pytest.raises(ValueError, match="access_token") as refused:
        ShopifyCredentials(shop_url="test-shop.myshopify.com", access_token=token)
    assert "shpat" not in str(refused.value)


@pytest.mark.os_agnostic
def test_a_token_past_its_end_is_not_used_when_its_renewal_fails() -> None:
    tokens, client = Tokens(lifetime=timedelta(minutes=-1)), Client([ANSWER])
    session = open_session(app_login(), token_provider=tokens, graphql_client=client)
    session.execute_graphql(QUERY)
    tokens.failure = AuthenticationError("no answer")
    with pytest.raises(AuthenticationError):
        session.execute_graphql(QUERY)


_BRIEF = timedelta(seconds=0.5)


class _Brief(LastingSession):
    """Leaves a renewal that failed alone for a short while."""

    renewal_pause = _BRIEF


class _Impatient(LastingSession):
    """Tries an early renewal that failed again at once."""

    renewal_pause = timedelta()


class _AllRefusedTogether:
    """Refuses the first token only once every thread has sent its query with it."""

    def __init__(self, threads: int) -> None:
        self._together = threading.Barrier(threads, timeout=5)
        self._token = ""

    def configure(self, shop_url: str, api_version: str, access_token: str) -> None:
        del shop_url, api_version
        self._token = access_token

    def execute(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        del query, variables
        if self._token == "token-1":
            self._together.wait()
            raise http_error(401)
        return ANSWER


@pytest.mark.os_agnostic
def test_many_queries_refused_at_once_log_in_once() -> None:
    tokens = Tokens()
    session = open_session(app_login(), token_provider=tokens, graphql_client=_AllRefusedTogether(8))
    answers: list[dict[str, Any]] = []
    threads = [threading.Thread(target=lambda: answers.append(session.execute_graphql(QUERY))) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert (answers, tokens.asked) == ([ANSWER] * 8, 2)


@pytest.mark.os_agnostic
def test_a_fixed_access_token_needs_no_login_and_is_not_renewed() -> None:
    fixed = ShopifyCredentials(shop_url="test-shop.myshopify.com", access_token="fixed")
    tokens, client = Tokens(), Client([ANSWER, http_error(401)])
    session = open_session(fixed, token_provider=tokens, graphql_client=client)
    session.execute_graphql(QUERY)
    with pytest.raises(urllib.error.HTTPError):
        session.execute_graphql(QUERY)
    assert (tokens.asked, len(client.sent), client.sent[0][2]) == (0, 2, "fixed")


@pytest.mark.os_agnostic
def test_a_login_without_any_credentials_is_refused_at_once() -> None:
    with pytest.raises(AuthenticationError, match="client_id"):
        open_session(ShopifyCredentials(shop_url="test-shop.myshopify.com"))


@pytest.mark.os_agnostic
def test_a_query_gives_up_waiting_for_another_ones_login() -> None:
    tokens, client = Tokens(held=threading.Event()), Client([ANSWER])
    session = open_session(app_login(), timeout=0.05, token_provider=tokens, graphql_client=client)
    first = threading.Thread(target=session.execute_graphql, args=(QUERY,))
    first.start()
    try:
        assert tokens.waiting.wait(5)
        with pytest.raises(NoUsableAnswerError, match="login") as caught:
            session.execute_graphql(QUERY)
        assert caught.value.may_have_run is False
    finally:
        assert tokens.held is not None
        tokens.held.set()
        first.join(5)
    assert tokens.asked == 1


@pytest.mark.os_agnostic
def test_a_closed_session_sends_nothing() -> None:
    client = Client([ANSWER])
    session = open_session(app_login(), token_provider=Tokens(), graphql_client=client)
    logout(session)
    with pytest.raises(SessionNotActiveError):
        session.execute_graphql(QUERY)
    assert client.sent == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("answers", [[ANSWER], [http_error(401), ANSWER]], ids=["first login", "after a 401"])
def test_a_query_waiting_for_a_login_is_not_sent_once_the_session_is_closed(answers: list[dict[str, Any] | Exception]) -> None:
    class ClosedMeanwhile(Tokens):
        def obtain_token(self, shop_url: str, client_id: str, client_secret: str) -> tuple[str, datetime]:
            if self.asked == len(answers) - 1:
                logout(session)
            return super().obtain_token(shop_url, client_id, client_secret)

    client = Client(list(answers))
    session = open_session(app_login(), token_provider=ClosedMeanwhile(), graphql_client=client)
    with pytest.raises(SessionNotActiveError):
        session.execute_graphql(QUERY)
    assert client.answers == [ANSWER]


@pytest.mark.os_agnostic
def test_a_closed_session_fetches_no_token() -> None:
    tokens = Tokens()
    session = open_session(app_login(), token_provider=tokens, graphql_client=Client())
    logout(session)
    with pytest.raises(SessionNotActiveError):
        session.refresh_token()
    assert tokens.asked == 0


@pytest.mark.os_agnostic
def test_a_throttled_query_is_asked_again_after_a_pause() -> None:
    pauses: list[float] = []
    client = Client([THROTTLED, THROTTLED, ANSWER])
    assert session_on(client, pauses=pauses).execute_graphql(QUERY) == ANSWER
    assert pauses == [5.0, 5.0]


@pytest.mark.os_agnostic
def test_a_query_throttled_to_the_end_hands_back_shopifys_refusal() -> None:
    pauses: list[float] = []
    client = Client([THROTTLED] * 7)
    assert session_on(client, pauses=pauses).execute_graphql(QUERY) == THROTTLED
    assert (len(client.sent), len(pauses)) == (6, 5)


@pytest.mark.os_agnostic
def test_without_a_retry_policy_a_throttled_query_is_answered_at_once() -> None:
    client = Client([THROTTLED])
    session = open_session(app_login(), throttle_retry=None, token_provider=Tokens(), graphql_client=client)
    assert session.execute_graphql(QUERY) == THROTTLED


@pytest.mark.os_agnostic
def test_login_waits_only_when_told_to() -> None:
    pauses: list[float] = []
    for policy, answers in ((None, [ANSWER, THROTTLED]), (ThrottleRetry(sleep=pauses.append), [ANSWER, THROTTLED, ANSWER])):
        client = Client(list(answers))
        session = login(app_login(), token_provider=Tokens(), graphql_client=client, throttle_retry=policy)
        session.execute_graphql(QUERY)
        assert client.answers == []
    assert pauses == [5.0]


@pytest.mark.os_agnostic
def test_a_throttled_query_is_not_sent_once_login_s_session_is_closed() -> None:
    client = Client([ANSWER, THROTTLED, ANSWER])
    policy = ThrottleRetry(sleep=lambda _seconds: logout(session))
    session = login(app_login(), token_provider=Tokens(), graphql_client=client, throttle_retry=policy)
    with pytest.raises(SessionNotActiveError):
        session.execute_graphql(QUERY)
    assert client.answers == [ANSWER]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("pause", "tries"), [(-1.0, 6), (float("nan"), 6), (5.0, 0)])
def test_a_senseless_policy_is_refused(pause: float, tries: int) -> None:
    with pytest.raises(ValueError, match="must be"):
        ThrottleRetry(pause=pause, tries=tries)
