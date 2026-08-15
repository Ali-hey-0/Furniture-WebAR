"""Tests for the credential-safe Tripo wallet diagnostic."""

import json
from typing import Any
from unittest.mock import patch

from scripts.check_tripo_balance import fetch_balance


class ResponseStub:
    def __enter__(self) -> "ResponseStub":
        return self

    def __exit__(self, *args: Any) -> None:
        del args

    def read(self) -> bytes:
        return json.dumps(
            {"code": 0, "data": {"balance": 550, "frozen": 50}}
        ).encode("utf-8")


def test_fetch_balance_uses_official_endpoint_without_exposing_key() -> None:
    with patch(
        "scripts.check_tripo_balance.urlopen", return_value=ResponseStub()
    ) as mocked_urlopen:
        result = fetch_balance(
            "tsk-secret-value",
            "https://api.tripo3d.ai/v2/openapi",
        )

    assert result == {"balance": 550.0, "frozen": 50.0}
    request = mocked_urlopen.call_args.args[0]
    assert request.full_url.endswith("/user/balance")
    assert request.headers["Authorization"] == "Bearer tsk-secret-value"


def test_fetch_balance_rejects_non_official_base_url() -> None:
    try:
        fetch_balance("tsk-secret-value", "https://example.com/openapi")
    except ValueError as exc:
        assert "api.tripo3d.ai" in str(exc)
    else:
        raise AssertionError("non-official Tripo endpoint was accepted")
