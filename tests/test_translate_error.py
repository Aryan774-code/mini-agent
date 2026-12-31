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
        def __init__(self, message: str = "", status_code: int = 0, body: Any = None) -> None:
            super().__init__(message)
            self.message = message
            self.status_code = status_code
            self.body = body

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
        ("PermissionDeniedError", ("no", 403), "The API did not permit the request (HTTP 403)."),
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


def _denied(sdk: ModuleType, body: Any, message: str = "Error code: 403") -> Exception:
    error: Exception = sdk.PermissionDeniedError(message, 403, body)
    return error


def test_a_403_is_not_reported_as_a_bad_key_and_passes_on_what_the_server_said(sdk: ModuleType) -> None:
    # The error body of the Messages API: {"type": "error", "error": {"type", "message"}, "request_id"}.
    body = {
        "type": "error",
        "error": {"type": "permission_error", "message": "Model 'claude-sonnet-5-6' is not offered by this gateway"},
        "request_id": "req_stub",
    }
    text = str(_translate_error(_denied(sdk, body)))
    assert text == (
        "The API did not permit the request (HTTP 403 permission_error): "
        "Model 'claude-sonnet-5-6' is not offered by this gateway"
    )
    assert "credentials" not in text and "ANTHROPIC_API_KEY" not in text
    # A 401 still points at the key, and says nothing else.
    unauthorized = sdk.AuthenticationError("Error code: 401", 401, {"error": {"message": "invalid x-api-key"}})
    assert str(_translate_error(unauthorized)) == "The API rejected the credentials in ANTHROPIC_API_KEY."


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (None, "The API did not permit the request (HTTP 403)."),
        ("<html>Forbidden</html>", "The API did not permit the request (HTTP 403)."),
        ({"error": "nope"}, "The API did not permit the request (HTTP 403)."),
        ({"error": {"type": "permission_error"}}, "The API did not permit the request (HTTP 403 permission_error)."),
        ({"error": {"type": "Not A Type!", "message": "  spread\nover\tlines \x1b[31m "}},
         "The API did not permit the request (HTTP 403): spread over lines \\x1b[31m"),
        ({"message": "flat shape"}, "The API did not permit the request (HTTP 403): flat shape"),
        ({"error": {"message": "x" * 900}}, "The API did not permit the request (HTTP 403): " + "x" * 300 + "..."),
    ],
)  # fmt: skip
def test_a_403_copes_with_whatever_body_came_back(sdk: ModuleType, body: Any, expected: str) -> None:
    assert str(_translate_error(_denied(sdk, body))) == expected


def test_the_key_is_removed_from_a_message_that_is_passed_on(
    sdk: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", " sk-test-in-env ")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token-in-env")
    said = "key sk-test-in-env (token-in-env, sk-on-the-client) may not use this model"
    denied = _denied(sdk, {"error": {"type": "permission_error", "message": said}})
    text = str(_translate_error(denied, secrets=("sk-on-the-client", "", None)))
    assert text.endswith(": key [removed] ([removed], [removed]) may not use this model")
    bad_request = sdk.BadRequestError(f"Error code: 400 - {said}", 400)
    text = str(_translate_error(bad_request, secrets=("sk-on-the-client",)))
    assert text == "The API rejected the request: Error code: 400 - key [removed] ([removed], [removed]) may not use this model"


@pytest.mark.parametrize(
    ("body", "message", "expected"),
    [
        ({"error": {"type": "invalid_request_error", "message": "max_tokens: too large"}}, "Error code: 400 - {...}",
         "The API rejected the request: max_tokens: too large"),
        ({"message": "flat shape"}, "Error code: 400 - {...}", "The API rejected the request: flat shape"),
        ({"error": {"message": "  spread\nover\tlines \x1b]0;title\x07 "}}, "",
         "The API rejected the request: spread over lines \\x1b]0;title\\x07"),
        ({"error": {"message": "x" * 900}}, "", "The API rejected the request: " + "x" * 300 + "..."),
        (None, "<html>\n\x1b[31mBad\nrequest</html>", "The API rejected the request: <html> \\x1b[31mBad request</html>"),
        ("text", "y" * 900, "The API rejected the request: " + "y" * 300 + "..."),
        ({"error": {"message": " \n "}}, "", "The API rejected the request."),
    ],
)  # fmt: skip
def test_a_400_message_is_cleaned_and_cut_like_a_403(
    sdk: ModuleType, body: Any, message: str, expected: str
) -> None:
    assert str(_translate_error(sdk.BadRequestError(message, 400, body))) == expected


def test_a_key_across_the_cut_of_a_400_message_is_not_shown_in_part(sdk: ModuleType) -> None:
    body = {"error": {"message": "x" * 290 + " sk-on-the-client-is-long"}}
    text = str(_translate_error(sdk.BadRequestError("", 400, body), secrets=("sk-on-the-client-is-long",)))
    assert "sk-on" not in text and text.endswith("x [removed]")


def test_generate_keeps_the_clients_own_key_out_of_a_403(sdk: ModuleType) -> None:
    def create(**kwargs: Any) -> Any:
        raise _denied(sdk, {"error": {"type": "permission_error", "message": "sk-client-key is not allowed"}})

    client = SimpleNamespace(messages=SimpleNamespace(create=create), api_key="sk-client-key")
    with pytest.raises(ModelError) as caught:
        AnthropicModel(client=client).generate(ModelRequest("", (Message("user", "hi"),), ()))
    assert str(caught.value) == "The API did not permit the request (HTTP 403 permission_error): [removed] is not allowed"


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
