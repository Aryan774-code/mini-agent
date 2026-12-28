"""A model that replays a fixed script, for offline demos and tests."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..types import ModelRequest, ModelResponse, ToolCall
from .base import ModelError

_PLACEHOLDER = re.compile(r"\{\{\s*(last_result|result:(\d+))\s*\}\}")
_STEP_KEYS = ("text", "tool_calls")
_CALL_KEYS = ("name", "arguments")


def _unknown_keys(found: Mapping[str, Any], allowed: tuple[str, ...], where: str) -> None:
    for key in found:
        if key not in allowed:
            raise ModelError(
                f"{where}: unknown key {str(key)!r} (allowed: {', '.join(allowed)})"
            )


def validate_steps(steps: Any) -> None:
    """Check the shape of a script, so a typo is reported before the run starts.

    Raises:
        ModelError: naming the step, and the tool call within it, that is wrong.
    """
    if isinstance(steps, (str, bytes, Mapping)) or not isinstance(steps, Sequence):
        raise ModelError("A script must be a list of steps")
    for number, step in enumerate(steps, start=1):
        where = f"step {number}"
        if not isinstance(step, Mapping):
            raise ModelError(f"{where}: must be an object, got {type(step).__name__}")
        _unknown_keys(step, _STEP_KEYS, where)
        if not isinstance(step.get("text", ""), str):
            raise ModelError(f"{where}: 'text' must be a string")
        calls = step.get("tool_calls", [])
        if not isinstance(calls, (list, tuple)):
            raise ModelError(f"{where}: 'tool_calls' must be a list")
        for index, spec in enumerate(calls, start=1):
            call = f"{where}, tool call {index}"
            if not isinstance(spec, Mapping):
                raise ModelError(f"{call}: must be an object, got {type(spec).__name__}")
            _unknown_keys(spec, _CALL_KEYS, call)
            name = spec.get("name")
            if not isinstance(name, str) or not name.strip():
                raise ModelError(f"{call}: 'name' is required and must be a non-empty string")
            if not isinstance(spec.get("arguments", {}), Mapping):
                raise ModelError(f"{call}: 'arguments' must be an object")


class ScriptedModel:
    """Returns pre-written turns in order, ignoring what the conversation says.

    Each step is a mapping with optional ``text`` and ``tool_calls`` (a list of
    ``{"name": ..., "arguments": {...}}``). A step with tool calls stops for
    tool use; a step without ends the run.

    Because a script cannot know what tools will return, strings may contain
    placeholders that are filled from the tool results visible in the request:
    ``{{last_result}}`` is the most recent result and ``{{result:N}}`` is the
    N-th (counting from 1).

    Args:
        steps: The turns to replay.

    Raises:
        ModelError: if a step is malformed, for example a tool call without a
            ``name`` or a misspelt key such as ``tool_call``.
    """

    def __init__(self, steps: Sequence[Mapping[str, Any]]) -> None:
        validate_steps(steps)
        self._steps = [dict(step) for step in steps]
        self._index = 0
        self._calls_made = 0

    @classmethod
    def from_file(cls, path: str | Path) -> ScriptedModel:
        """Load a script from a JSON file shaped like ``{"steps": [...]}``."""
        try:
            # utf-8-sig: Windows editors often save "UTF-8 with BOM".
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except OSError as exc:
            reason = exc.strerror or type(exc).__name__
            raise ModelError(f"Cannot read script {str(path)!r}: {reason}") from exc
        except UnicodeDecodeError as exc:
            raise ModelError(f"Script {str(path)!r} is not UTF-8 text") from exc
        except json.JSONDecodeError as exc:
            raise ModelError(f"Script {str(path)!r} is not valid JSON: {exc}") from exc
        except RecursionError as exc:
            raise ModelError(f"Script {str(path)!r} is not valid JSON: nested too deeply") from exc
        steps = data.get("steps") if isinstance(data, dict) else None
        if not isinstance(steps, list):
            raise ModelError(f"Script {str(path)!r} must be an object with a 'steps' list")
        try:
            return cls(steps)
        except ModelError as exc:
            raise ModelError(f"Script {str(path)!r}: {exc}") from exc

    @property
    def remaining(self) -> int:
        """Number of scripted turns not yet played."""
        return len(self._steps) - self._index

    def generate(self, request: ModelRequest) -> ModelResponse:
        """Return the next scripted turn."""
        if self._index >= len(self._steps):
            raise ModelError("The script has no more steps")
        step = self._steps[self._index]
        self._index += 1

        results = [
            result.content
            for message in request.messages
            for result in message.tool_results
        ]

        def fill(value: Any) -> Any:
            if isinstance(value, str):
                return _PLACEHOLDER.sub(lambda m: self._lookup(m, results), value)
            if isinstance(value, list):
                return [fill(item) for item in value]
            if isinstance(value, dict):
                return {key: fill(item) for key, item in value.items()}
            return value

        calls = []
        for spec in step.get("tool_calls", []):
            self._calls_made += 1
            calls.append(
                ToolCall(
                    id=f"call_{self._calls_made}",
                    name=spec["name"],
                    arguments=fill(spec.get("arguments", {})),
                )
            )
        return ModelResponse(
            text=fill(step.get("text", "")),
            tool_calls=tuple(calls),
            stop_reason="tool_use" if calls else "end_turn",
        )

    @staticmethod
    def _lookup(match: re.Match[str], results: list[str]) -> str:
        if not results:
            return "(no tool result yet)"
        if match.group(2) is None:
            return results[-1]
        index = int(match.group(2))
        if 1 <= index <= len(results):
            return results[index - 1]
        return f"(no tool result {index})"
