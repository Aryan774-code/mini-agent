"""The model interface the agent loop talks to."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..types import ModelRequest, ModelResponse


class ModelError(Exception):
    """A model backend failed or is misconfigured."""


@runtime_checkable
class Model(Protocol):
    """Anything that can turn a conversation into the next assistant turn."""

    def generate(self, request: ModelRequest) -> ModelResponse:
        """Return the model's next turn for ``request``."""
        ...
