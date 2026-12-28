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
    """

    def __init__(self, steps: Sequence[Mapping[str, Any]]) -> None:
        self._steps = [dict(step) for step in steps]
        self._index = 0
        self._calls_made = 0

    @classmethod
    def from_file(cls, path: str | Path) -> ScriptedModel:
        """Load a script from a JSON file shaped like ``{"steps": [...]}``."""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except OSError as exc:
            raise ModelError(f"Cannot read script {str(path)!r}: {exc.strerror}") from exc
        except json.JSONDecodeError as exc:
            raise ModelError(f"Script {str(path)!r} is not valid JSON: {exc}") from exc
        steps = data.get("steps") if isinstance(data, dict) else None
        if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
            raise ModelError(f"Script {str(path)!r} must be an object with a 'steps' list")
        return cls(steps)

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
