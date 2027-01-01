# Changelog

All notable changes to this project will be documented in this file following
the [Keep a Changelog](https://keepachangelog.com/) format.


## [Unreleased]

## [2.3.0] - 2027-01-01

### Added

- `iter_orders(session, updated_since=..., query=..., with_buyer=False)` reads orders page by page,
  each with all its lines, amounts and statuses. The buyer's e-mail and addresses are asked for only
  with `with_buyer=True`; the query does not name them otherwise. New models `Order`, `OrderLine`,
  `OrderBuyer` and `PostalAddress`.
- `open_session(credentials)` opens a session for a service that keeps running: it asks for a token
  when the first query needs one, renews it five minutes before its end and once after HTTP 401,
  writes no file and can be used from several threads. Every function takes it like a session from
  `login()`.
- `ThrottleRetry(pause=5.0, tries=6)` waits and asks again when Shopify answers `THROTTLED`. It is on
  in `open_session()`; `login(throttle_retry=...)` takes it too and waits for nothing without it.
- `set_inventory_quantities(session, quantities, location_id=...)` sets up to 250 quantities per
  request and returns one result per item: set, stale (the item holds neither the quantity named as
  the one to replace nor the wanted one), refused, not sent, or unclear (it may have been set). Items Shopify refuses are taken out and the
  others sent again; a write whose answer was lost is asked for once more under the same key.
- `iter_variant_stock()` reads every variant with the quantity it holds at a location,
  `get_stock_levels()` the quantities of some inventory items, `iter_variant_listings()` every variant
  with its product's page, and `find_variant_listings()` the ones with a SKU.
- `session.graphql_client` is a client for `create_sku_resolver(graphql_client=...)` whose queries use the
  session's login.
- `NoUsableAnswerError`, a `ShopifyError` of the functions above: Shopify could not be reached or its
  reply cannot be used. `may_have_run` tells whether the request may still have been carried out.
- `GraphQLError.beside_result` is true when one of the functions above got errors and a result in the
  same reply, so the request was carried out at least in part. False does not rule that out.

### Changed

- A session from `login()` sends nothing any more after `logout()`: `execute_graphql()` raises
  `SessionNotActiveError`, also when the logout comes while a throttled query waits.
- `set_inventory()` and `adjust_inventory()` send the form API version 2026-07 requires: an
  idempotency key, and `changeFromQuantity: null` in place of `ignoreCompareQuantity`, which that
  version no longer knows. Checked against the schemas of 2026-01, 2026-04, 2026-07 and 2026-10; the
  default version stays 2026-01.
- A refused inventory write names every reason with Shopify's error code, not only the first,
  and `GraphQLError.errors` holds them.

### Fixed

- The `repr` of a session and of `ShopifyCredentials` no longer shows the access token or the client
  secret, and a refused value of the credentials is not quoted in the error.
- An access token holding a line break, a blank inside or a character outside ASCII is refused when the
  credentials are built; it failed later, at the request. Blanks around the token are taken off.
- A failed login's answer is cut after 500 characters in the log and in the error; a whole web page went there.
- A mutation error Shopify reports for the whole request (`field: null`) keeps its message; the
  caller got a validation error about `field` instead.

## [2.2.1] - 2026-12-13

### Changed

- JSON is read and written with pydantic-core (through the existing `pydantic` dependency) on
  every interpreter, free-threaded 3.14t and 3.15t included: the token cache file, Admin API
  request and response bodies, `--json` input and the CLI's JSON output. orjson is no longer a
  dependency: it ships no free-threaded build and carries four unpatched advisories
  (PYSEC-2026-4403 to 4406). The output is the same JSON, NaN and infinity still written as
  `null`; a UTC datetime is written with `Z` rather than `+00:00`.
- Runtime floors raised: `lib_layered_config>=9.1.1` and `lib_log_rich>=8.3.1`, the releases
  that dropped orjson too.

### Fixed

- `--json` text given on the command line or on stdin that holds a byte that is not valid UTF-8
  is reported as `Invalid JSON` (exit 1); pydantic-core alone raised `TypeError` for it.
- A GraphQL query whose server stalls during the TLS handshake raises `GraphQLTimeoutError`, as a
  stall anywhere else does. The worker's socket timeout equals the caller's deadline, and when it
  fired first during the handshake urllib's `URLError` reached the caller instead. A token request
  that stalls the same way now reports that no complete answer came within the timeout, not
  the urllib error text.

## [2.2.0] - 2026-12-10

### Added

- `ShopifyTokenProvider(timeout=...)` bounds the OAuth token request. It defaults to the new
  `DEFAULT_TOKEN_TIMEOUT_SECONDS` (30.0, the value that was hard-coded before) and refuses a
  value that is not a finite number of seconds greater than 0 and at most 2147483. Pass the
  provider to `login(credentials, token_provider=...)`, or wrap it with
  `create_cached_token_provider(cache_path=..., delegate=...)` to keep the token cache.

### Fixed

- `ShopifyGraphQLClient`'s timeout now bounds the call. When it expired, `execute()` raised
  `GraphQLTimeoutError` only after the hung request had ended on its own, because leaving the
  thread pool waited for the query thread; a server that sent one byte now and then kept every
  socket read under the timeout and held the caller as long as it kept sending. The query thread
  is no longer waited for and finishes in the background.
- The token request is bounded the same way: a token endpoint that stays silent or trickles its
  reply makes `obtain_token()` raise `AuthenticationError` after `timeout` seconds instead of
  waiting for the server. An HTTP error body is read inside that limit too; a cut-off error body
  used to escape as `http.client.IncompleteRead` instead of `AuthenticationError`.

## [2.1.3] - 2026-11-12

### Fixed

- A failure while shutting down logging no longer replaces the command's result: `main()` used to
  end in a `RuntimeError` traceback ("Queue worker failed to stop within the allotted timeout") when a
  log sink such as an unreachable Graylog stalled lib_log_rich's queue, losing the exit code of a
  finished command. It now prints one warning on stderr and keeps the exit code.
- `notebooks/Quickstart.ipynb` installs the checkout it runs in, so CI's "Execute notebooks" job
  tests the commit under test. It used to install `git+https://github.com/...` every time, which is
  the pushed default branch, so a pull request's notebook run tested the code already there.
  Outside a checkout (a downloaded notebook) it still installs from GitHub.

- The test suite no longer reads the app and host configuration layers of the machine it runs on. An
  autouse fixture points lib_layered_config's three app-root variables (`LIB_LAYERED_CONFIG_ETC`,
  `_MAC_APP_ROOT`, `_PROGRAMDATA`) at an empty directory under `tmp_path`, so a system-wide deploy
  (for example a `/etc/xdg/<slug>/config.d/99-*.toml`) can no longer fail tests locally while CI
  stays green.
- The test suite no longer reads the developer's own user configuration layer. A new autouse fixture,
  `user_layer_in_tmp_path`, points the user layer (`XDG_CONFIG_HOME`, `LIB_LAYERED_CONFIG_MAC_HOME_ROOT`,
  `_APPDATA`, `_LOCALAPPDATA`) at an empty directory under `tmp_path`; it leaves `HOME` alone, because
  git and uv read it.
- The doctests under `src/` no longer run against the machine's configuration layers: a fixture in
  `tests/conftest.py` never reaches them. The two layer redirects now live in a rootdir `conftest.py`,
  their variable lists in `tests/layer_roots.py`; pyproject sets `testpaths` to include `src` and
  `tests` (which keeps the root `conftest.py` out of doctest collection), adds `tests` to `pythonpath`
  and pyright's `extraPaths`, and gives pyright an execution environment rooted at `tests/`. A test
  checks that every doctest collected from `src/` gets both redirects.
- The `health` fix-suggestion test for a connection error now compares the two lines naming the shop
  exactly, so a wrong shop host such as `xtest.myshopify.com` no longer passes it.
- An image file upload decides between the Google Cloud Storage PUT and the multipart POST from the
  parsed staged-upload URL instead of a substring search: it is GCS when the host is
  `storage.googleapis.com` or a subdomain of it, or when a query parameter name starts with `X-Goog-`.
  A URL that only mentions the GCS host or an `X-Goog-` name elsewhere (for example
  `storage.googleapis.com.example.net`, or in the path or a query value) now gets the POST.

### Changed

- Requires `lib_log_rich>=8.2.0`, which backs off from an unreachable Graylog instead of stalling
  the log queue.

## [2.1.2] - 2026-10-15

### Fixed

- The source distribution ships only the package, its tests, its docs, `README.md`, `LICENSE`,
  `CHANGELOG.md` and `pyproject.toml` (an include list). Earlier sdists also carried every other
  root file and, in a local build, anything hidden only through `.git/info/exclude` or a nested
  `.gitignore`. `tests/test_packaging.py` builds the sdist and wheel and checks both; `hatchling`
  joins the dev extra for it.

### Changed

- Ruff selects `C90` (mccabe), so a function over cyclomatic complexity 10, the house hard limit,
  now fails `make test`; before, nothing enforced it.

### Tests

- The `os_windows`, `os_macos`, `os_linux` and `os_posix` markers now skip a test off its platform
  (`pytest_runtest_setup` in `tests/conftest.py`); registered in `pyproject.toml` alone they skipped
  nothing, so a test trusting its marker ran everywhere. `tests/test_platform_markers.py` pins it.

## [2.1.1] - 2026-10-15

### Added
- Python 3.14 and 3.15 are supported versions: declared in the classifiers, so CI and `make test-all` run them.
- `uv.lock` is committed, and `[tool.uv] exclude-newer` sets a cooldown that keeps releases younger
  than it out of the lock. CI installs exactly the locked tree on push and pull request; the nightly
  scheduled run still resolves afresh to catch upstream breakage early.

### Changed
- The install section explains why installing with uv protects against supply-chain attacks and why
  a plain `pip install` from PyPI does not.

## [2.1.0] - 2026-10-12

### Fixed
- **The cache factory validates its config sections at the boundary.** A digit-only
  `SHOPIFY__MYSQL__PASSWORD`, user, database or host, a digit-only cache `json_path` and a
  digit-only `mysql_table` were read from the raw config mapping and handed to the MySQL and JSON
  cache adapters as ints. The factory now validates the cache and `[shopify.mysql]` sections with
  the typed config models, which moved to `lib_shopify_graphql.cache_config` (still importable from
  `lib_shopify_graphql.cli`), and builds the adapter from one pure, connection-free spec.
- **A digit-only `.env` value no longer stops the program.** lib_layered_config 7.1 reads an
  unquoted `.env` or environment value that spells a number losslessly as an int, so
  `SHOPIFY__MYSQL__PASSWORD=123456` or `SHOPIFY__CLIENT_ID=424242` reached a text setting as a
  number and was refused with `Input should be a valid string`. `ShopifyCredentials`,
  `TokenCacheConfig`, `SKUCacheConfig` and `MySQLConfig` now turn such a number back into the
  text the operator wrote, and the logging setup does the same for `LIB_LOG_RICH__SERVICE` and
  `LIB_LOG_RICH__ENVIRONMENT`. Numeric settings still read as numbers and a non-numeric value
  for one is still refused.

## [2.0.10] - 2026-10-05

### Fixed
- `python -m lib_shopify_graphql` now runs `cli.main()`, the function the console scripts run, instead of a separate session: a usage error or unknown command exits 2 (was 1) and traceback handling matches the console script.

### Changed
- Raised dependency floors across major versions: lib_layered_config 7.0.1 (was 5.6.2), filelock 4.0.12 (was 3.32.4); the test suite passes against them. Also raised the remaining dependency and dev tool floors.

## [2.0.8] - 2026-07-24

### Fixed
- Latest ruff (0.16) widened its default rule set from ~0 (no explicit `select`) to ~920 rules, turning CI red with hundreds of newly-enforced violations across unrelated families. Pinned the project's actual lint policy with an explicit curated `[tool.ruff.lint].select` (mirroring the bitranox CLI template) plus targeted per-file-ignores, then fixed the real violations at the root: converted ~120 f-string logging calls to lazy `%`-style formatting (`G004`), added `from err`/`from None` to every bare `raise` inside an `except` block (`B904`), moved trivial deferred imports to module top and kept genuine circular-import/test-monkeypatch deferrals with a documented `# noqa: PLC0415`, made internal helpers and Click callbacks keyword-only to fix `PLR0917` without breaking call sites, replaced blind `pytest.raises(Exception)` with the concrete `pydantic.ValidationError` (and `dataclasses.FrozenInstanceError` where the tested type is a plain frozen dataclass, not a Pydantic model) for `B017`, and decomposed `config_show.display_config` into smaller helpers to clear `PLR0912`/`PLC0206`.
- `PLW0603` (module-level singleton caches in `composition.py` / `shopify_client/_common.py`), `PLR0913` on public adapter/API constructors with independent config or DI-seam parameters, and `S608`/`S310` (parametrized MySQL queries with a validated table name; `urlopen` against a validated `.myshopify.com` shop URL) are genuine, already-accepted designs - documented with narrow `# noqa` comments (kept as a separate `#` comment from any existing bandit `# nosec`, since a merged comment stops bandit's own suppression from matching) rather than loosening the ruff rule set.

### Changed
- Bumped internal dependency floors and `ruff>=0.16.0` (dev pin, to match the version now enforced by the curated select).

### Changed
- Added a `cli/typed_click.py` facade wrapping rich-click's `option` / `version_option` / `argument` decorators behind explicit, fully-known signatures, keeping the CLI strict-clean under pyright (`reportUnknownMemberType`) without disabling the rule (ignore isolated to the facade).
- Bumped internal dependency floors: `lib_cli_exit_tools>=2.3.2`, `lib_log_rich>=6.3.5`, `lib_layered_config>=5.5.2`.

## [2.0.6] - 2026-06-01

### Changed
- Replaced the `httpx` runtime dependency with `httpx2` (the Pydantic-stewarded continuation of HTTPX) for staged image uploads in `shopify_client/_images.py`; `httpx2` is an API-compatible drop-in, so only the import name changed (`httpx.put`/`httpx.post`/`httpx.HTTPError` → `httpx2.*`). The integration test helper was updated to `httpx2.Client` accordingly
- Refreshed `[tool.pip-audit].ignore-vulns`: removed entries no longer flagged (pip symlink, pillow FITS, authlib, cryptography, lxml, python-multipart, prior uv wheel-RECORD) and added `paramiko` CVE-2026-44405 and `uv` GHSA-4gg8-gxpx-9rph (both developer-toolchain-only, not runtime dependencies)
- Bumped runtime and dev dependency floors (`rich-click`, `lib_cli_exit_tools`, `orjson`, `pydantic`, `ruff`, `build`, `textual`, `pymysql`)

### Fixed
- Restored pyright's built-in default excludes (`**/node_modules`, `**/__pycache__`, `**/.*`) in `[tool.pyright]`, which were silently overridden once an explicit `exclude` list was set. A populated local `.venv` no longer causes the `make test` pyright stage to crawl `site-packages` and hang

## [2.0.5] - 2026-04-24

### Fixed
- Replaced `Iterator[ShopifySession]` with `Generator[ShopifySession]` as the return annotation of `cli._common.shopify_session` to clear a pyright 1.1.409 `reportDeprecated` error on `@contextmanager`

### Changed
- Refreshed `[tool.pip-audit].ignore-vulns` in `pyproject.toml`: removed entries no longer flagged (setuptools, pynacl, urllib3, virtualenv, pygments, CVE-2026-25645/CVE-2026-26007) and added current environment-only vulnerabilities (authlib, cryptography, lxml, pillow FITS, pip symlink, python-multipart, uv wheel RECORD)
- Bumped dev and runtime dependency floors (`lib_log_rich`, `lib_layered_config`, `filelock`, `orjson`, `pydantic`, `pytest`, `pytest-cov`, `ruff`, `pyright`, `build`, `codecov-cli`, `textual`)
- Updated CI/CD workflow matrix (codecov-action v6, pip-audit warning-only), removed Snyk badge from `README.md`

## [2.0.4] - 2026-03-09

### Changed
- Extracted `_check_graphql_errors()` helper to `shopify_client/_common.py`, replacing duplicate error-checking across 6 modules
- Inlined 6 trivial wrapper functions that only delegated to `_check_graphql_errors()`
- Added `shopify_session()` context manager to `cli/_common.py`, consolidating login/logout boilerplate across 4 CLI modules
- Split `adapters/parsers.py` (1112 lines) into 5 focused submodules: `_errors`, `_truncation`, `_products`, `_input_builders`, `_mutations`
- Added `@lru_cache` to `get_default_cache_dir()` to avoid redundant platform detection
- Updated CLAUDE.md: removed stale `scripts/` references, updated CLI package structure, replaced `test-slow` with `testintegration`

### Removed
- Removed stale `tests/zpool_list_ok_sample.json` fixture from unrelated project

### Fixed
- README CI badge now points to correct workflow (`default_cicd_public.yml`)

## [2.0.3] - 2026-03-09

### Changed
- Migrated build tooling from `scripts/` to `bmk` (persistent uv tool)
- Updated CI integration test workflow to use `make testintegration`
- Bumped dependency minimum versions (filelock, orjson, ruff, bandit, textual, import-linter, hatchling)
- Fixed shell script formatting in `reset_git_history.sh` (4-space indent, shellcheck compliance)

### Removed
- Removed legacy `scripts/` directory (replaced by bmk)
- Removed obsolete `test_scripts.py`

### Fixed
- Registered `local_only` pytest marker in `pyproject.toml` to suppress warnings
- Updated CI/CD runner and action versions

## [2.0.2] - 2026-02-13

### Changed
- Updated CI/CD workflows (GitHub Actions metadata extraction, macOS bash 4+ support)
- Restored devcontainer configuration

### Fixed
- Added CVE ignore entries for CVE-2026-1703, CVE-2026-25990, CVE-2026-26007 in pip-audit
- Updated .gitignore to not exclude .devcontainer directory

## [2.0.1] - 2026-02-01

### Added
- `local_only` pytest marker to skip integration tests in CI environments (when `CI=true` or `CI=1`)
- All integration test classes now marked with both `@pytest.mark.integration` and `@pytest.mark.local_only`

## [2.0.0] - 2026-01-13

### Changed
- **Data Architecture Enforcement** - Replaced `dict[str, Any]` with typed Pydantic models throughout:
  - `GraphQLErrorLocation` - Typed model for error locations
  - `GraphQLErrorExtensions` - Typed model for error metadata with `extra="allow"`
  - `VariantMutationResult` - Typed variant mutation response
  - `VariantsBulkUpdateResponse` - Typed bulk update response wrapper
  - `TruncationInfo`, `TruncationFields`, `FieldTruncationInfo` - Truncation analysis models
  - `StagedUploadParameter` - Typed staged upload parameters
  - `_AdaptersCache` TypedDict for type-safe adapter storage

- **Consolidated StrEnum compatibility** to single `_compat.py` module for Python 3.10 support

- **Updated parsers to return typed models**:
  - `parse_variant_from_mutation()` accepts `VariantMutationResult` model
  - `parse_staged_upload_target()` returns `StagedUploadTarget` model
  - `get_truncation_info()` returns `TruncationInfo` model

- **StagedUploadTarget.parameters** changed from `dict[str, str]` to `list[StagedUploadParameter]`
  - Added `get_parameters_dict()` method for boundary conversion

### Removed
- Removed `cast()` calls in adapter cache - TypedDict provides proper typing
- Removed duplicate StrEnum compatibility shims (consolidated to `_compat.py`)

## [2.0.9] - 2026-08-01
### Fixed
- **Console output no longer crashes on a legacy codepage.** A Windows console at codepage 1252
  hands Python an `errors="strict"` stream, so writing a non-ASCII character such as a check mark
  raised `UnicodeEncodeError: 'charmap' codec can't encode character` and the command exited
  non-zero *after* its work had already succeeded. Click does not protect against this, and Rich
  raises the same way through its own writer. The new `safe_console` module degrades at the sink:
  a UTF-8 terminal still receives the character, and only a stream that cannot encode it sees
  `[OK]` / `[X]` / `[!]`. Every `click.echo` call site routes through it, and a test fails if a
  module reaches for `click.echo` or builds an unwrapped `Console(file=sys.stdout)` again.


## [2.0.8] - 2026-07-24

## [2.0.7] - 2026-06-14

## [2.0.6] - 2026-06-01

## [2.0.5] - 2026-04-24

## [2.0.4] - 2026-03-09

## [2.0.3] - 2026-03-09

### Added
- `test-slow` target added to interactive TUI menu for running integration tests


## [1.0.0] - 2026-01-13

### Added
- **Clean Architecture refactoring** with layered separation:
  - `domain/` - Core domain layer (pure Python, no external dependencies)
  - `application/` - Application layer with Protocol-based port interfaces
  - `adapters/` - Adapter implementations for Shopify SDK
  - `composition.py` - Composition root for dependency injection

- **Port interfaces (Protocols)** for testability and DI:
  - `TokenProviderPort` - OAuth token provider interface
  - `GraphQLClientPort` - GraphQL query execution interface
  - `SessionManagerPort` - Session lifecycle management interface

- **Adapter implementations** in `adapters/shopify_sdk.py`:
  - `ShopifyTokenProvider` - OAuth client credentials grant implementation
  - `ShopifyGraphQLClient` - GraphQL query executor using Shopify SDK
  - `ShopifySessionManager` - Session activation/deactivation

- **Dependency injection support**:
  - `create_adapters()` - Factory for adapter bundles
  - `get_default_adapters()` - Singleton default adapters
  - `AdapterBundle` - TypedDict for all adapters
  - `login()` now accepts optional adapter parameters for custom implementations

- **import-linter contracts** to enforce architecture boundaries:
  - Clean Architecture layers (adapters -> application -> domain)
  - Domain has no framework dependencies (no shopify, pydantic)
  - Application ports have no adapter dependencies

- **Comprehensive API documentation** in README.md:
  - Full parameter tables for all functions and models
  - Default values documented for all attributes
  - Code examples for all major use cases
  - Architecture overview with layer diagram


## [0.0.1] - 2026-01-08
- Initial project setup from template
- OAuth 2.0 Client Credentials Grant authentication
- GraphQL product queries with typed Pydantic models
- CLI with rich-click styling
- Layered configuration with lib_layered_config
- Rich structured logging with lib_log_rich
