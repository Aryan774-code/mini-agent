"""Provider-neutral data types shared by the agent, models and tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .tools import Tool

Role = Literal["user", "assistant", "tool"]


@dataclass(frozen=True)
class ToolCall:
    """A request from the model to run one tool."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    """What happened when the runtime executed a :class:`ToolCall`."""

    call_id: str
    name: str
    content: str
    is_error: bool = False


@dataclass(frozen=True)
class Message:
    """One entry in the conversation.

    * ``user`` messages carry ``content``.
    * ``assistant`` messages carry ``content`` and any ``tool_calls``.
    * ``tool`` messages carry the ``tool_results`` for the preceding assistant
      message.

    ``raw`` optionally keeps the provider's own representation of an assistant
    turn so an adapter can replay it unchanged on the next request.
    """

    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_results: tuple[ToolResult, ...] = ()
    raw: Any = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class ModelRequest:
    """Everything a model needs to produce its next turn."""

    system: str
    messages: tuple[Message, ...]
    tools: tuple[Tool, ...]
    #: True when older messages were dropped from ``messages`` by the memory policy.
    history_truncated: bool = False


@dataclass(frozen=True)
class ModelResponse:
    """One model turn: text, tool calls, or both.

    ``stop_reason`` is ``"tool_use"`` when the model wants its tool calls run
    and ``"end_turn"`` when it has finished. Leave it out and it is worked out
    from the turn: ``"tool_use"`` if there are tool calls, ``"end_turn"`` if
    not. Any other value (for example ``"max_tokens"`` or ``"refusal"``) ends
    the run without executing tools.
    """

    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    stop_reason: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    raw: Any = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if not self.stop_reason:
            object.__setattr__(self, "stop_reason", "tool_use" if self.tool_calls else "end_turn")
