"""Tests for how SDK exceptions become short ``ModelError`` messages.

The ``anthropic`` package is not a test dependency, so a stand-in module with
the same exception names and class hierarchy is put in ``sys.modules``.
"""

from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from mini_agent.models import ModelError
from mini_agent.models.anthropic import AnthropicModel, _build_client, _translate_error
from mini_agent.types import Message, ModelRequest


def _fake_sdk() -> ModuleType:
    module = ModuleType("anthropic")

    class APIError(Exception):
        def __init__(self, message: str = "", status_code: int = 0) -> None:
            super().__init__(message)
            self.message = message
            self.status_code = status_code

    class APIConnectionError(APIError): ...

    class APITimeoutError(APIConnectionError): ...

    class APIStatusError(APIError): ...

    names = (
        "BadRequestError",
        "AuthenticationError",
        "PermissionDeniedError",
        "NotFoundError",
        "RateLimitError",
        "InternalServerError",
    )
    module.APIError = APIError  # type: ignore[attr-defined]
    module.APIConnectionError = APIConnectionError  # type: ignore[attr-defined]
    module.APITimeoutError = APITimeoutError  # type: ignore[attr-defined]
    module.APIStatusError = APIStatusError  # type: ignore[attr-defined]
    for name in names:
        setattr(module, name, type(name, (APIStatusError,), {}))

    class Anthropic:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    module.Anthropic = Anthropic  # type: ignore[attr-defined]
    return module


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    module = _fake_sdk()
    monkeypatch.setitem(sys.modules, "anthropic", module)
    return module


@pytest.mark.parametrize(
    ("name", "args", "expected"),
    [
        ("RateLimitError", ("slow down", 429), "The API rate limit was reached; try again later."),
        ("AuthenticationError", ("bad key", 401), "The API rejected the credentials in ANTHROPIC_API_KEY."),
        ("PermissionDeniedError", ("no", 403), "The API rejected the credentials in ANTHROPIC_API_KEY."),
        ("NotFoundError", ("model: nope", 404), "The API does not know the requested model."),
        ("BadRequestError", ("max_tokens too large", 400), "The API rejected the request: max_tokens too large"),
        ("InternalServerError", ("oops", 529), "The API returned HTTP 529."),
        ("APIStatusError", ("teapot", 418), "The API returned HTTP 418."),
        ("APIConnectionError", ("dns",), "Could not reach the API."),
        ("APITimeoutError", ("slow",), "Could not reach the API."),
        ("APIError", ("something else",), "Model call failed (APIError)."),
    ],
)
def test_each_sdk_exception_has_its_own_message(
    sdk: ModuleType, name: str, args: tuple[Any, ...], expected: str
) -> None:
    error = _translate_error(getattr(sdk, name)(*args))
    assert isinstance(error, ModelError)
    assert str(error) == expected


def test_other_exceptions_report_only_their_type(sdk: ModuleType) -> None:
    error = _translate_error(KeyError("sk-ant-secret-looking-value"))
    assert str(error) == "Model call failed (KeyError)."


def test_without_the_sdk_the_type_name_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "anthropic", None)  # makes "import anthropic" fail
    assert str(_translate_error(TimeoutError("x"))) == "Model call failed (TimeoutError)."


def test_generate_raises_the_translated_error_and_keeps_the_cause(sdk: ModuleType) -> None:
    original = sdk.RateLimitError("slow down", 429)

    def create(**kwargs: Any) -> Any:
        raise original

    model = AnthropicModel(client=SimpleNamespace(messages=SimpleNamespace(create=create)))
    with pytest.raises(ModelError, match="rate limit") as caught:
        model.generate(ModelRequest("", (Message("user", "hi"),), ()))
    assert caught.value.__cause__ is original


def test_build_client_needs_a_key_and_the_sdk(monkeypatch: pytest.MonkeyPatch, sdk: ModuleType) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ModelError, match="ANTHROPIC_API_KEY is not set"):
        _build_client()

    monkeypatch.setenv("ANTHROPIC_API_KEY", "  test-key  ")
    assert _build_client().kwargs == {"api_key": "test-key"}

    monkeypatch.setitem(sys.modules, "anthropic", None)
    with pytest.raises(ModelError, match="not installed"):
        _build_client()
