"""The lasting login: when a token is fetched, and what happens when Shopify asks for patience."""

from __future__ import annotations

import threading
import urllib.error
from datetime import timedelta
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
    session = open_session(app_login(), token_provider=tokens, graphql_client=client)
    session.execute_graphql(QUERY)
    tokens.failure = AuthenticationError("no answer")
    session.execute_graphql(QUERY)
    tokens.failure = None
    session.execute_graphql(QUERY)
    assert [token for _query, _variables, token in client.sent] == ["token-1", "token-1", "token-3"]


@pytest.mark.os_agnostic
def test_a_token_past_its_end_is_not_used_when_its_renewal_fails() -> None:
    tokens, client = Tokens(lifetime=timedelta(minutes=-1)), Client([ANSWER])
    session = open_session(app_login(), token_provider=tokens, graphql_client=client)
    session.execute_graphql(QUERY)
    tokens.failure = AuthenticationError("no answer")
    with pytest.raises(AuthenticationError):
        session.execute_graphql(QUERY)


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
@pytest.mark.parametrize(("pause", "tries"), [(-1.0, 6), (float("nan"), 6), (5.0, 0)])
def test_a_senseless_policy_is_refused(pause: float, tries: int) -> None:
    with pytest.raises(ValueError, match="must be"):
        ThrottleRetry(pause=pause, tries=tries)
