"""JSON given on the command line with a byte that is not valid UTF-8 is reported as invalid JSON.

On POSIX such an argv byte reaches Python as a lone surrogate (surrogateescape).
"""

from __future__ import annotations

import pytest

from lib_shopify_graphql.cli._products import _read_json_input  # pyright: ignore[reportPrivateUsage]


@pytest.mark.os_agnostic
def test_an_argument_holding_a_lone_surrogate_is_invalid_json(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        _read_json_input('{"title": "a' + chr(0xDCFF) + '"}')
    assert raised.value.code == 1
    assert "Invalid JSON" in capsys.readouterr().err
