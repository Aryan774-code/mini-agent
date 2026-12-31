"""Optional adapter for the Anthropic Messages API tool-use format.

Requires the ``anthropic`` extra (``pip install "mini-agent[anthropic]"``).
The SDK is imported lazily, so the rest of the package has no dependencies.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

from ..trace import escape_control
from ..types import Message, ModelRequest, ModelResponse, ToolCall
from .base import ModelError

DEFAULT_MODEL = "claude-sonnet-5-6"
MODEL_ENV_VAR = "MINI_AGENT_MODEL"
BASE_URL_ENV_VAR = "ANTHROPIC_BASE_URL"
_THINKING_TYPES = frozenset({"thinking", "redacted_thinking"})
#: Never shown, even when the server repeats one of them in an error message.
_SECRET_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
#: How much of a server's own error message is passed on.
MAX_SERVER_MESSAGE_CHARS = 300


def _block_type(block: Any) -> str | None:
    """Return the ``type`` of a content block given as an SDK object or a dict."""
    if isinstance(block, dict):
        return block.get("type")
    return getattr(block, "type", None)


def resolve_base_url(base_url: str | None = None) -> str | None:
    """Return the address requests go to, or ``None`` for the SDK's default.

    ``base_url`` wins over ``$ANTHROPIC_BASE_URL``; an empty value counts as
    not set. The address is where the API key is sent, so it is checked here
    rather than left for the first request to fail on.

    Raises:
        ModelError: if the value is not an ``http://`` or ``https://`` address
            with a host, or if it carries a user name or password.
    """
    value = (base_url or "").strip() or os.environ.get(BASE_URL_ENV_VAR, "").strip()
    if not value:
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
        has_login = parts.username is not None or parts.password is not None
        _ = parts.port  # raises ValueError for a port that is not a number
    except ValueError:
        host, has_login, parts = None, False, None
    # The value itself is not echoed: a mistyped one may hold a credential.
    if parts is None or parts.scheme not in ("http", "https") or not host:
        raise ModelError(
            "The base URL must be an http:// or https:// address with a host "
            f"(check --base-url and {BASE_URL_ENV_VAR})."
        )
    if has_login:
        raise ModelError("The base URL must not contain a user name or password.")
    return value


def _build_client(base_url: str | None = None) -> Any:
    """Create an SDK client from ``ANTHROPIC_API_KEY``, or fail with a clear error."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise ModelError("ANTHROPIC_API_KEY is not set; the anthropic model cannot be used.")
    address = resolve_base_url(base_url)
    try:
        import anthropic
    except ImportError as exc:
        raise ModelError(
            "The 'anthropic' package is not installed. "
            'Install it with: pip install "mini-agent[anthropic]"'
        ) from exc
    # The key is passed explicitly so the client never picks up another credential,
    # and so is the address: the key goes there and nowhere else.
    if address is None:
        return anthropic.Anthropic(api_key=api_key)
    return anthropic.Anthropic(api_key=api_key, base_url=address)


def _without_secrets(text: str, secrets: Iterable[str | None] = ()) -> str:
    """``text`` with the API key and token replaced, wherever they come from."""
    known = [*secrets, *(os.environ.get(name) for name in _SECRET_ENV_VARS)]
    values = {value.strip() for value in known if isinstance(value, str) and value.strip()}
    for value in sorted(values, key=len, reverse=True):  # the longest first, in case one holds another
        text = text.replace(value, "[removed]")
    return text


def _server_error(exc: Exception) -> tuple[str, str]:
    """The error type and message a server put in its reply, each ``""`` when absent.

    The Messages API answers an error with ``{"type": "error", "error": {"type":
    ..., "message": ...}, "request_id": ...}``, which the SDK keeps as ``body``.
    A gateway may answer with something else, so nothing is assumed.
    """
    body = getattr(exc, "body", None)
    kind: Any = None
    message: Any = None
    if isinstance(body, Mapping):
        error = body.get("error")
        if isinstance(error, Mapping):
            kind, message = error.get("type"), error.get("message")
        else:
            message = body.get("message")
    kind = kind if isinstance(kind, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,40}", kind) else ""
    return kind, message if isinstance(message, str) else ""


def _passed_on(message: str, secrets: Iterable[str | None]) -> str:
    """A server's message made fit to show: no key, one line, no control characters, bounded."""
    text = escape_control(" ".join(_without_secrets(message, secrets).split()))
    if len(text) > MAX_SERVER_MESSAGE_CHARS:
        text = text[:MAX_SERVER_MESSAGE_CHARS] + "..."
    return text


def _translate_error(exc: Exception, secrets: Iterable[str | None] = ()) -> ModelError:
    """Map an SDK exception to a short :class:`ModelError`.

    ``secrets`` are values, besides the key and token in the environment, that
    must not appear in a message passed on from the server.
    """
    try:
        import anthropic
    except ImportError:
        return ModelError(f"Model call failed ({type(exc).__name__}).")

    if isinstance(exc, anthropic.RateLimitError):
        return ModelError("The API rate limit was reached; try again later.")
    if isinstance(exc, anthropic.AuthenticationError):
        return ModelError("The API rejected the credentials in ANTHROPIC_API_KEY.")
    if isinstance(exc, anthropic.PermissionDeniedError):
        # Not a bad key: the key was accepted, and what it asked for was refused
        # (a model the gateway does not offer, a workspace without access). Only
        # the server knows which, so its own words are passed on.
        kind, message = _server_error(exc)
        what = f"The API did not permit the request (HTTP 403{' ' + kind if kind else ''})"
        said = _passed_on(message, secrets)
        return ModelError(f"{what}: {said}" if said else f"{what}.")
    if isinstance(exc, anthropic.NotFoundError):
        return ModelError("The API does not know the requested model.")
    if isinstance(exc, anthropic.BadRequestError):
        # The SDK's own text wraps the whole reply; the server's message is enough.
        said = _passed_on(_server_error(exc)[1], secrets) or _passed_on(str(exc.message), secrets)
        return ModelError(f"The API rejected the request: {said}" if said else "The API rejected the request.")
    if isinstance(exc, anthropic.APIStatusError):
        return ModelError(f"The API returned HTTP {exc.status_code}.")
    if isinstance(exc, anthropic.APIConnectionError):
        return ModelError("Could not reach the API.")
    return ModelError(f"Model call failed ({type(exc).__name__}).")


class AnthropicModel:
    """Translates between mini-agent's types and ``client.messages.create``.

    Args:
        model: Model ID. Defaults to ``$MINI_AGENT_MODEL`` or ``claude-sonnet-5-6``.
        client: An object exposing ``messages.create``. Tests pass a stub; when
            omitted, a real SDK client is built from ``ANTHROPIC_API_KEY``.
        base_url: Where to send requests instead of the SDK's default, for
            example a local gateway. Defaults to ``$ANTHROPIC_BASE_URL``. The
            API key is sent to this address. Ignored when ``client`` is given.
        max_tokens: Per-response output cap (thinking and text together).
        effort: Value for ``output_config.effort``; an empty string omits it.
    """

    def __init__(
        self,
        model: str | None = None,
        *,
        client: Any | None = None,
        max_tokens: int = 16000,
        effort: str = "medium",
        base_url: str | None = None,
    ) -> None:
        self.model = model or os.environ.get(MODEL_ENV_VAR, "").strip() or DEFAULT_MODEL
        self.max_tokens = max_tokens
        self.effort = effort
        self._client = client if client is not None else _build_client(base_url)

    # -- request ---------------------------------------------------------------

    @staticmethod
    def _assistant_content(message: Message, strip_thinking: bool) -> list[Any]:
        """Content blocks for an assistant turn.

        When the turn came from this API, its original blocks are replayed
        unchanged, which is what the API expects for thinking blocks. If older
        messages have been dropped from the history, those thinking blocks no
        longer match the conversation they were produced in, so they are left
        out and only the text and tool calls are replayed.
        """
        if message.raw is not None:
            blocks = list(message.raw)
            if strip_thinking:
                blocks = [b for b in blocks if _block_type(b) not in _THINKING_TYPES]
            return blocks
        blocks = []
        if message.content:
            blocks.append({"type": "text", "text": message.content})
        for call in message.tool_calls:
            blocks.append(
                {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
            )
        return blocks

    def build_params(self, request: ModelRequest) -> dict[str, Any]:
        """Translate a :class:`ModelRequest` into Messages API keyword arguments."""
        messages: list[dict[str, Any]] = []
        for message in request.messages:
            if message.role == "user":
                messages.append({"role": "user", "content": message.content})
            elif message.role == "assistant":
                content = self._assistant_content(message, request.history_truncated)
                if content:
                    messages.append({"role": "assistant", "content": content})
            else:
                # Every result for one assistant turn goes back in one user message.
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": result.call_id,
                                "content": result.content,
                                "is_error": result.is_error,
                            }
                            for result in message.tool_results
                        ],
                    }
                )

        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": messages,
        }
        if request.system:
            params["system"] = request.system
        if request.tools:
            params["tools"] = [item.to_schema() for item in request.tools]
        if self.effort:
            params["output_config"] = {"effort": self.effort}
        return params

    # -- response --------------------------------------------------------------

    def _client_secrets(self) -> list[str]:
        """The credentials the client holds, which may differ from the environment's by now."""
        found = (getattr(self._client, name, None) for name in ("api_key", "auth_token"))
        return [value for value in found if isinstance(value, str)]

    def generate(self, request: ModelRequest) -> ModelResponse:
        """Call the Messages API once and convert the reply."""
        params = self.build_params(request)
        try:
            response = self._client.messages.create(**params)
        except Exception as exc:
            raise _translate_error(exc, self._client_secrets()) from exc

        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in response.content:
            kind = _block_type(block)
            if kind == "text":
                text_parts.append(block.text)
            elif kind == "tool_use":
                calls.append(ToolCall(id=block.id, name=block.name, arguments=dict(block.input)))

        usage = response.usage
        return ModelResponse(
            text="".join(text_parts),
            tool_calls=tuple(calls),
            stop_reason=response.stop_reason or "unknown",
            usage={
                "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
                "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
            },
            raw=list(response.content),
        )
