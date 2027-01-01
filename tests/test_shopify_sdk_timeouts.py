"""Timeout tests for the Shopify HTTP adapters, driven against real local sockets.

A timeout is only honest when the CALLER gets control back after about that long, whatever
the peer does. These tests run ``ShopifyTokenProvider`` and ``ShopifyGraphQLClient`` against
servers on 127.0.0.1 that misbehave in the two ways that matter:

- a silent server accepts the TCP connection and never sends a byte;
- a trickling server completes TLS, reads the request, then sends one byte of a response
  header every 0.1 s, so no single socket read ever reaches its own timeout.

Every test asserts the elapsed wall time, not only the error type: a timeout that raises the
right error only after the peer finally gave up is the defect these tests exist to catch.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from lib_shopify_graphql.adapters import DEFAULT_TOKEN_TIMEOUT_SECONDS
from lib_shopify_graphql.adapters.shopify_sdk import ShopifyGraphQLClient, ShopifyTokenProvider, _timed_out
from lib_shopify_graphql.exceptions import AuthenticationError, GraphQLTimeoutError

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator
    from pathlib import Path

#: The timeout the adapters are given in these tests.
TIMEOUT_SECONDS = 0.5
#: The timeout for a server that answers at once. These tests check that the answer arrives, not
#: how fast, so it is generous: a loaded Windows gate host missed TIMEOUT_SECONDS for a local answer.
ANSWER_TIMEOUT_SECONDS = 30.0
#: How long a misbehaving server keeps a connection open before it gives up and closes it.
#: Far above TIMEOUT_SECONDS, so a caller that waits for the peer is told apart from one that
#: returns on its own deadline.
HOLD_SECONDS = 3.0
#: Slack for thread start-up and a loaded CI runner; still well under HOLD_SECONDS.
MARGIN_SECONDS = 1.0
#: Gap between two trickled bytes: below TIMEOUT_SECONDS, so no single read times out.
TRICKLE_INTERVAL_SECONDS = 0.1
#: What the answering control server returns, shaped like both endpoints' success replies.
ANSWER_BODY = b'{"access_token": "shpat_test", "expires_in": 86399, "scope": "read_products", "data": {"shop": {"name": "Test"}}}'


# =============================================================================
# Local servers
# =============================================================================


@contextmanager
def _serve(handler: Callable[[socket.socket, threading.Event], None]) -> Generator[int, None, None]:
    """Run ``handler`` for every connection to a fresh 127.0.0.1 listener; yield its port.

    On exit every handler is told to stop and joined, so no connection outlives the test.
    """
    listener = socket.create_server(("127.0.0.1", 0))
    # A blocking accept() is not woken by close() from another thread on Linux; poll instead.
    listener.settimeout(0.05)
    stop = threading.Event()
    workers: list[threading.Thread] = []

    def accept_loop() -> None:
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            conn.settimeout(None)
            worker = threading.Thread(target=handler, args=(conn, stop), daemon=True)
            worker.start()
            workers.append(worker)

    acceptor = threading.Thread(target=accept_loop, daemon=True)
    acceptor.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        acceptor.join(timeout=5)
        listener.close()
        for worker in workers:
            worker.join(timeout=5)


def _silent(conn: socket.socket, stop: threading.Event) -> None:
    """Accept, send nothing, close after HOLD_SECONDS (or when the test ends)."""
    with conn:
        stop.wait(HOLD_SECONDS)


#: Opens a response whose header then never ends.
TRICKLE_HEADER = b"HTTP/1.1 200 OK\r\nX-Pad: "
#: Opens an error response whose announced body then arrives one byte at a time.
TRICKLE_ERROR_BODY = b"HTTP/1.1 401 Unauthorized\r\nContent-Type: text/plain\r\nContent-Length: 4096\r\n\r\n"


def _make_trickler(server_context: ssl.SSLContext, opening: bytes = TRICKLE_HEADER) -> Callable[[socket.socket, threading.Event], None]:
    """Build a handler that completes TLS, reads the request, sends ``opening``, then trickles."""

    def trickle(conn: socket.socket, stop: threading.Event) -> None:
        conn.settimeout(HOLD_SECONDS)
        try:
            with server_context.wrap_socket(conn, server_side=True) as tls:
                _read_request(tls)
                tls.sendall(opening)
                deadline = time.monotonic() + HOLD_SECONDS
                while time.monotonic() < deadline and not stop.wait(TRICKLE_INTERVAL_SECONDS):
                    tls.sendall(b"a")
        except OSError:
            # The client gave up and closed its end; that is the outcome under test.
            conn.close()

    return trickle


def _make_answerer(server_context: ssl.SSLContext, *, status: bytes = b"200 OK", body: bytes = ANSWER_BODY) -> Callable[[socket.socket, threading.Event], None]:
    """Build a handler that completes TLS and answers every request with one body."""

    def answer(conn: socket.socket, stop: threading.Event) -> None:
        del stop  # answers at once; nothing to wait for
        conn.settimeout(HOLD_SECONDS)
        try:
            with server_context.wrap_socket(conn, server_side=True) as tls:
                _read_request(tls)
                tls.sendall(
                    b"HTTP/1.1 "
                    + status
                    + b"\r\nContent-Type: application/json\r\nContent-Length: "
                    + str(len(body)).encode()
                    + b"\r\nConnection: close\r\n\r\n"
                    + body
                )
        except OSError:
            conn.close()

    return answer


def _read_request(tls: ssl.SSLSocket) -> None:
    """Read one whole HTTP request, head and Content-Length body.

    The body has to be consumed: closing a socket with unread input makes the kernel send a
    reset, which the client reports instead of the reply.
    """
    received = b""
    while b"\r\n\r\n" not in received:
        chunk = tls.recv(4096)
        if not chunk:
            return
        received += chunk
    head, _, body = received.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value.strip())
    while len(body) < length:
        chunk = tls.recv(4096)
        if not chunk:
            return
        body += chunk


def _issue_ca_and_server_cert(directory: Path) -> tuple[Path, ssl.SSLContext]:
    """Write a throwaway CA to ``directory`` and return its path plus a server context.

    The server certificate names IP 127.0.0.1 and chains to that CA, the shape the default
    client context accepts under OpenSSL's strict X.509 checks.
    """
    now = dt.datetime.now(dt.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "lib_shopify_graphql test CA")])
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(ca_ski, critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    server_key = ec.generate_private_key(ec.SECP256R1())
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")]))
        .issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_path = directory / "ca.pem"
    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    cert_path = directory / "server.pem"
    cert_path.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    key_path = directory / "server.key"
    key_path.write_bytes(
        server_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return ca_path, context


@pytest.fixture
def silent_port() -> Iterator[int]:
    """Port of a server that accepts and never answers."""
    with _serve(_silent) as port:
        yield port


@pytest.fixture
def trusted_server_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ssl.SSLContext]:
    """Server context whose certificate the client's DEFAULT context trusts.

    ``SSL_CERT_FILE`` is the external edge that points the default client context at the
    throwaway CA; the adapters themselves run unchanged. ``urlopen`` builds its TLS context
    once, inside the opener it caches on first use, so the cached opener is dropped before
    the test (to pick the CA up) and after it (so later tests build one without it).
    """
    ca_path, server_context = _issue_ca_and_server_cert(tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", str(ca_path))
    urllib.request.install_opener(None)  # type: ignore[arg-type]  # None is how the stdlib resets it
    try:
        yield server_context
    finally:
        urllib.request.install_opener(None)  # type: ignore[arg-type]


@pytest.fixture
def trickling_port(trusted_server_context: ssl.SSLContext) -> Iterator[int]:
    """Port of a trusted TLS server that trickles its reply one byte at a time."""
    with _serve(_make_trickler(trusted_server_context)) as port:
        yield port


@pytest.fixture
def trickling_error_port(trusted_server_context: ssl.SSLContext) -> Iterator[int]:
    """Port of a trusted TLS server that answers 401 and trickles the error body."""
    with _serve(_make_trickler(trusted_server_context, TRICKLE_ERROR_BODY)) as port:
        yield port


@pytest.fixture
def answering_port(trusted_server_context: ssl.SSLContext) -> Iterator[int]:
    """Port of a trusted TLS server that answers at once: the liveness control.

    The trickling tests pass on a fast refusal as readily as on a deadline unless the TLS
    set-up demonstrably works; this server proves it does.
    """
    with _serve(_make_answerer(trusted_server_context)) as port:
        yield port


def _assert_returned_on_own_deadline(elapsed: float) -> None:
    assert elapsed >= TIMEOUT_SECONDS * 0.8, f"returned after {elapsed:.3f}s, before the {TIMEOUT_SECONDS}s timeout"
    assert elapsed < TIMEOUT_SECONDS + MARGIN_SECONDS, f"returned after {elapsed:.3f}s; the {TIMEOUT_SECONDS}s timeout did not bound the call"


# =============================================================================
# ShopifyTokenProvider
# =============================================================================


@pytest.mark.os_agnostic
class TestTokenProviderTimeout:
    """The token request honours a caller-chosen timeout."""

    def test_default_timeout_is_thirty_seconds(self) -> None:
        provider = ShopifyTokenProvider()

        assert provider.timeout == DEFAULT_TOKEN_TIMEOUT_SECONDS == 30.0

    def test_keeps_a_chosen_timeout(self) -> None:
        assert ShopifyTokenProvider(timeout=2.5).timeout == 2.5

    def test_accepts_an_integer_timeout_as_seconds(self) -> None:
        provider = ShopifyTokenProvider(timeout=5)

        assert provider.timeout == 5.0
        assert isinstance(provider.timeout, float)

    def test_silent_server_fails_with_authentication_error_after_the_timeout(self, silent_port: int) -> None:
        provider = ShopifyTokenProvider(timeout=TIMEOUT_SECONDS)

        start = time.monotonic()
        with pytest.raises(AuthenticationError, match="Failed to obtain access token") as excinfo:
            provider.obtain_token(f"127.0.0.1:{silent_port}", "client-id", "client-secret")
        elapsed = time.monotonic() - start

        _assert_returned_on_own_deadline(elapsed)
        assert excinfo.value.shop_url == f"127.0.0.1:{silent_port}"

    def test_answering_server_returns_the_token(self, answering_port: int) -> None:
        token, _ = ShopifyTokenProvider(timeout=ANSWER_TIMEOUT_SECONDS).obtain_token(f"127.0.0.1:{answering_port}", "client-id", "client-secret")

        assert token == "shpat_test"

    def test_a_refusal_answered_with_a_whole_page_is_cut_in_the_log_and_the_error(
        self, trusted_server_context: ssl.SSLContext, caplog: pytest.LogCaptureFixture
    ) -> None:
        page = b"the reason" + b"x" * 5000
        with _serve(_make_answerer(trusted_server_context, status=b"401 Unauthorized", body=page)) as port, pytest.raises(AuthenticationError) as refused:
            ShopifyTokenProvider(timeout=ANSWER_TIMEOUT_SECONDS).obtain_token(f"127.0.0.1:{port}", "client-id", "client-secret")

        assert "HTTP 401 - the reason" in str(refused.value)
        logged = [str(vars(record)["body"]) for record in caplog.records if "body" in vars(record)]
        assert [text[:10] for text in logged] == ["the reason"]
        assert max(len(str(refused.value)), *map(len, logged)) < 700

    def test_trickling_server_fails_with_authentication_error_after_the_timeout(self, trickling_port: int) -> None:
        provider = ShopifyTokenProvider(timeout=TIMEOUT_SECONDS)

        start = time.monotonic()
        with pytest.raises(AuthenticationError, match="Failed to obtain access token"):
            provider.obtain_token(f"127.0.0.1:{trickling_port}", "client-id", "client-secret")
        elapsed = time.monotonic() - start

        _assert_returned_on_own_deadline(elapsed)

    def test_trickled_error_body_fails_with_authentication_error_after_the_timeout(self, trickling_error_port: int) -> None:
        provider = ShopifyTokenProvider(timeout=TIMEOUT_SECONDS)

        start = time.monotonic()
        with pytest.raises(AuthenticationError, match="Failed to obtain access token"):
            provider.obtain_token(f"127.0.0.1:{trickling_error_port}", "client-id", "client-secret")
        elapsed = time.monotonic() - start

        _assert_returned_on_own_deadline(elapsed)


@pytest.mark.os_agnostic
class TestTokenProviderTimeoutRefusals:
    """A timeout that cannot bound anything is refused at construction."""

    @pytest.mark.parametrize("timeout", [0, 0.0, -1, -0.5, float("nan"), float("inf"), float("-inf"), 2147484, 2147483.5, 10**400])
    def test_refuses_a_value_outside_the_range(self, timeout: float) -> None:
        with pytest.raises(ValueError, match=r"timeout must be a finite number of seconds greater than 0 and at most 2147483"):
            ShopifyTokenProvider(timeout=timeout)

    def test_accepts_the_largest_value(self) -> None:
        assert ShopifyTokenProvider(timeout=2147483).timeout == 2147483.0

    @pytest.mark.parametrize("timeout", [True, False, "5", None, b"5"])
    def test_refuses_a_value_that_is_not_a_number(self, timeout: object) -> None:
        with pytest.raises(TypeError, match="timeout must be a number of seconds"):
            ShopifyTokenProvider(timeout=timeout)  # type: ignore[arg-type]


# =============================================================================
# ShopifyGraphQLClient
# =============================================================================


@pytest.mark.os_agnostic
class TestGraphQLClientTimeout:
    """The GraphQL timeout bounds the caller's wait, not only each socket operation."""

    def test_silent_server_raises_graphql_timeout_error_after_the_timeout(self, silent_port: int) -> None:
        client = ShopifyGraphQLClient(timeout=TIMEOUT_SECONDS)
        client.configure(f"127.0.0.1:{silent_port}", "2026-01", "token")

        start = time.monotonic()
        with pytest.raises(GraphQLTimeoutError) as excinfo:
            client.execute("{ shop { name } }")
        elapsed = time.monotonic() - start

        _assert_returned_on_own_deadline(elapsed)
        assert excinfo.value.timeout == TIMEOUT_SECONDS

    def test_answering_server_returns_the_response(self, answering_port: int) -> None:
        client = ShopifyGraphQLClient(timeout=ANSWER_TIMEOUT_SECONDS)
        client.configure(f"127.0.0.1:{answering_port}", "2026-01", "token")

        assert client.execute("{ shop { name } }")["data"] == {"shop": {"name": "Test"}}

    def test_trickling_server_raises_graphql_timeout_error_after_the_timeout(self, trickling_port: int) -> None:
        client = ShopifyGraphQLClient(timeout=TIMEOUT_SECONDS)
        client.configure(f"127.0.0.1:{trickling_port}", "2026-01", "token")

        start = time.monotonic()
        with pytest.raises(GraphQLTimeoutError) as excinfo:
            client.execute("{ shop { name } }")
        elapsed = time.monotonic() - start

        _assert_returned_on_own_deadline(elapsed)
        assert excinfo.value.timeout == TIMEOUT_SECONDS


# =============================================================================
# Which errors are timeouts
# =============================================================================

#: A request ends with whichever timer fires first, the caller's deadline or the worker's socket
#: timeout; each of these forms must read as a timeout, and nothing else may.
_TIMEOUT_FORMS = [
    pytest.param(FuturesTimeoutError(), True, id="the-deadline"),
    pytest.param(TimeoutError("The read operation timed out"), True, id="a-socket-read"),
    pytest.param(
        urllib.error.URLError(TimeoutError("_ssl.c:1126: The handshake operation timed out")),
        True,
        id="a-tls-handshake-urllib-wraps",
    ),
    pytest.param(urllib.error.URLError(ConnectionRefusedError(111, "refused")), False, id="a-refused-connection"),
    pytest.param(urllib.error.URLError("Name or service not known"), False, id="an-unknown-host"),
    pytest.param(
        urllib.error.HTTPError("https://shop.example/", 504, "Gateway Timeout", {}, None),  # type: ignore[arg-type]
        False,
        id="an-http-error-status",
    ),
]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("error", "is_timeout"), _TIMEOUT_FORMS)
def test_a_timeout_reads_as_one_in_every_form_it_arrives_in(error: BaseException, is_timeout: bool) -> None:
    assert _timed_out(error) is is_timeout
