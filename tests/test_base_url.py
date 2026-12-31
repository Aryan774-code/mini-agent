"""The base URL setting, tested against a local stub that speaks the Messages format.

Nothing here leaves the machine: the stub listens on 127.0.0.1 and the real
``anthropic`` SDK is pointed at it. The tests that need the SDK are skipped
when it is not installed.
"""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from mini_agent import Agent, ToolRegistry, tool
from mini_agent.cli import main
from mini_agent.models import ModelError
from mini_agent.models.anthropic import AnthropicModel, resolve_base_url

KEY = "sk-test-0123456789-not-a-real-key"
EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


@tool
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


def _message(content: list[dict[str, Any]], stop_reason: str) -> dict[str, Any]:
    """A Messages API reply body."""
    return {
        "id": "msg_stub",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-6",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 11, "output_tokens": 5},
    }


TOOL_TURN = _message(
    [
        {"type": "text", "text": "Adding."},
        {"type": "tool_use", "id": "toolu_stub_1", "name": "add", "input": {"a": 2, "b": 3}},
    ],
    "tool_use",
)
FINAL_TURN = _message([{"type": "text", "text": "The sum is 5."}], "end_turn")


class Stub:
    """A local HTTP server that records every request and replays canned replies."""

    def __init__(self, *replies: tuple[int, dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                stub.requests.append(
                    {"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body}
                )
                status, reply = stub.replies.pop(0) if stub.replies else (500, _error("api_error"))
                payload = json.dumps(reply).encode("utf-8")
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: Any) -> None:  # keep the test output quiet
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


def _key_sent(request: dict[str, Any]) -> str | None:
    """The credential a request carried.

    Current SDK releases send the key as ``Authorization: Bearer``; older ones
    used ``x-api-key``. Either way it must be our key and nothing else.
    """
    headers = request["headers"]
    bearer = headers.get("authorization", "")
    return headers.get("x-api-key") or (bearer.removeprefix("Bearer ") if bearer else None)


def _error(kind: str, message: str = "stub error") -> dict[str, Any]:
    return {"type": "error", "error": {"type": kind, "message": message}, "request_id": "req_stub"}


@pytest.fixture
def stubs(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Stub]]:
    """Two stubs: the tests check that only the configured one is called."""
    pytest.importorskip("anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    # A proxy set on the developer's machine must not get these requests.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    pair = [Stub((200, TOOL_TURN), (200, FINAL_TURN)), Stub((200, TOOL_TURN), (200, FINAL_TURN))]
    yield pair
    for stub in pair:
        stub.close()


# --- the setting itself -------------------------------------------------------


def test_the_option_wins_over_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_base_url() is None
    assert resolve_base_url("  ") is None
    monkeypatch.setenv("ANTHROPIC_BASE_URL", " http://127.0.0.1:8080 ")
    assert resolve_base_url() == "http://127.0.0.1:8080"
    assert resolve_base_url("") == "http://127.0.0.1:8080"
    assert resolve_base_url("https://gateway.example/claude") == "https://gateway.example/claude"
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "")
    assert resolve_base_url() is None


@pytest.mark.parametrize(
    "value", ["127.0.0.1:8080", "ftp://example.com", "http://", "file:///etc/passwd", "http://[::1", "http://h:port"]
)
def test_an_address_that_cannot_work_is_refused_before_any_request(value: str) -> None:
    with pytest.raises(ModelError, match="http:// or https://") as caught:
        resolve_base_url(value)
    assert value == "http://" or value not in str(caught.value)


def test_an_address_with_a_password_is_refused_and_not_echoed() -> None:
    with pytest.raises(ModelError, match="user name or password") as caught:
        resolve_base_url("https://user:hunter2@gateway.example")
    assert "hunter2" not in str(caught.value)


def test_cli_base_url_needs_the_anthropic_model(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["run", "t", "--script", str(EXAMPLES / "demo.json"), "--base-url", "http://127.0.0.1:1"])
    assert code == 2
    assert "--base-url needs --model anthropic" in capsys.readouterr().err


def test_cli_rejects_a_bad_base_url_with_exit_code_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    assert main(["run", "t", "--model", "anthropic", "--base-url", "gateway.local:8080", "--json"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "http:// or https://" in captured.err
    assert KEY not in captured.err


# --- against the stub, through the real SDK ------------------------------------


def test_a_full_tool_loop_through_the_real_sdk(stubs: list[Stub]) -> None:
    used, other = stubs
    model = AnthropicModel(base_url=used.url)
    result = Agent(model, ToolRegistry([add]), system="Be exact.").run("What is 2 + 3?")

    assert result.ok and result.output == "The sum is 5."
    assert result.usage == {"input_tokens": 22, "output_tokens": 10}
    assert other.requests == []

    first, second = used.requests
    assert first["path"] == second["path"] == "/v1/messages"
    assert _key_sent(first) == KEY and _key_sent(second) == KEY
    assert "anthropic-version" in first["headers"]
    assert first["body"]["model"] == "claude-sonnet-5-6"
    assert first["body"]["system"] == "Be exact."
    assert first["body"]["messages"] == [{"role": "user", "content": "What is 2 + 3?"}]
    assert first["body"]["tools"] == [add.to_schema()]
    assert first["body"].get("stream") in (None, False)
    # The assistant turn is replayed and the result goes back in one user message.
    assistant, results = second["body"]["messages"][1:]
    assert assistant["role"] == "assistant"
    assert [block["type"] for block in assistant["content"]] == ["text", "tool_use"]
    assert assistant["content"][1]["id"] == "toolu_stub_1"
    assert assistant["content"][1]["input"] == {"a": 2, "b": 3}
    assert results == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "toolu_stub_1", "content": "5", "is_error": False}
        ],
    }


def test_the_environment_variable_sets_the_address(
    stubs: list[Stub], monkeypatch: pytest.MonkeyPatch
) -> None:
    used, other = stubs
    monkeypatch.setenv("ANTHROPIC_BASE_URL", used.url)
    assert Agent(AnthropicModel(), ToolRegistry([add])).run("add").ok
    assert len(used.requests) == 2 and other.requests == []


def test_the_option_beats_the_environment_and_the_key_goes_only_there(
    stubs: list[Stub], monkeypatch: pytest.MonkeyPatch
) -> None:
    used, other = stubs
    monkeypatch.setenv("ANTHROPIC_BASE_URL", other.url)
    assert Agent(AnthropicModel(base_url=used.url), ToolRegistry([add])).run("add").ok
    assert [_key_sent(request) for request in used.requests] == [KEY, KEY]
    assert other.requests == []


def test_cli_run_json_through_the_stub(
    stubs: list[Stub], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    used, other = stubs
    used.replies[0] = (
        200,
        _message(
            [{"type": "tool_use", "id": "toolu_1", "name": "calculator", "input": {"expression": "17 * 23"}}],
            "tool_use",
        ),
    )
    trace = tmp_path / "trace.jsonl"
    code = main(
        ["run", "What is 17 * 23?", "--model", "anthropic", "--base-url", used.url, "--json",
         "--sandbox", str(tmp_path), "--trace-out", str(trace)]
    )  # fmt: skip
    captured = capsys.readouterr()
    result = json.loads(captured.out)

    assert code == 0 and result["ok"] is True
    assert result["answer"] == "The sum is 5."
    assert result["model"] == "claude-sonnet-5-6"
    assert result["usage"] == {"input_tokens": 22, "output_tokens": 10}
    assert [(call["name"], call["content"]) for call in result["tool_calls"]] == [("calculator", "391")]
    assert other.requests == [] and len(used.requests) == 2
    for text in (captured.out, captured.err, trace.read_text(encoding="utf-8")):
        assert KEY not in text


@pytest.mark.parametrize(
    ("status", "kind", "expected"),
    [
        (401, "authentication_error", "rejected the credentials"),
        (403, "permission_error", "did not permit the request (HTTP 403 permission_error): the key [removed] is wrong"),
        (400, "invalid_request_error", "The API rejected the request: the key [removed] is wrong"),
        (404, "not_found_error", "does not know the requested model"),
    ],
)
def test_an_error_from_the_address_ends_the_run_without_showing_the_key(
    stubs: list[Stub],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    status: int,
    kind: str,
    expected: str,
) -> None:
    used, _ = stubs
    used.replies[:] = [(status, _error(kind, f"the key {KEY} is wrong"))]
    trace = tmp_path / "trace.jsonl"
    code = main(
        ["run", "t", "--model", "anthropic", "--base-url", used.url, "--json", "--trace-out", str(trace)]
    )
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert code == 1 and result["stop_reason"] == "model_error"
    assert expected in result["error"]
    # A 400 and a 403 pass the server's own words on, with the key taken out.
    for text in (captured.out, captured.err, trace.read_text(encoding="utf-8")):
        assert KEY not in text


def test_a_gateway_that_does_not_offer_the_model_is_not_reported_as_a_bad_key(
    stubs: list[Stub], capsys: pytest.CaptureFixture[str]
) -> None:
    used, _ = stubs
    said = "Model 'claude-sonnet-5-6' is not offered by this gateway"
    used.replies[:] = [(403, _error("permission_error", said))]
    code = main(["run", "What is 17 * 23?", "--model", "anthropic", "--base-url", used.url, "--json"])
    result = json.loads(capsys.readouterr().out)
    assert code == 1 and result["stop_reason"] == "model_error"
    assert result["error"].endswith(f"The API did not permit the request (HTTP 403 permission_error): {said}")
    assert "credentials" not in result["error"]


def test_an_address_nobody_listens_on_is_a_model_error(
    stubs: list[Stub], capsys: pytest.CaptureFixture[str]
) -> None:
    with socket.socket() as probe:  # a port that is free, and stays closed
        probe.bind(("127.0.0.1", 0))
        closed = f"http://127.0.0.1:{probe.getsockname()[1]}"
    model = AnthropicModel(base_url=closed)
    model._client = model._client.with_options(max_retries=0)  # keep the test quick
    result = Agent(model).run("hello")
    assert result.stopped == "model_error" and "Could not reach the API" in (result.error or "")
    assert KEY not in (result.error or "") and KEY not in json.dumps(result.trace.to_dict())
    assert all(stub.requests == [] for stub in stubs)
