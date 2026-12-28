"""Conversation memory with a simple truncation policy."""

from __future__ import annotations

from dataclasses import dataclass

from .types import Message


@dataclass(frozen=True)
class Window:
    """The slice of history sent to the model on one step."""

    messages: tuple[Message, ...]
    dropped: int

    @property
    def truncated(self) -> bool:
        """True when at least one stored message was left out."""
        return self.dropped > 0


class ConversationMemory:
    """Stores every message and hands the model a bounded window of them.

    The policy is deliberately simple:

    * the first message (the original task) and the latest user message (the
      current task, when the memory is reused for several runs) are always
      kept, so the model never loses sight of what it was asked to do;
    * after that, only the most recent messages are kept, up to
      ``max_messages`` in total;
    * tool results are never kept without the assistant message that requested
      them, because they are meaningless on their own;
    * the latest exchange is always kept whole, even if that takes the window
      over a very small ``max_messages``. Without it the model would never see
      the results it just asked for.

    Nothing is deleted: :attr:`messages` always holds the full history, which
    is what the trace and tests read.

    Args:
        max_messages: Target size of the window. Must be at least 2.
    """

    def __init__(self, max_messages: int = 40) -> None:
        if max_messages < 2:
            raise ValueError("max_messages must be at least 2")
        self.max_messages = max_messages
        self._messages: list[Message] = []

    def __len__(self) -> int:
        return len(self._messages)

    @property
    def messages(self) -> tuple[Message, ...]:
        """The complete, untruncated history."""
        return tuple(self._messages)

    def add(self, message: Message) -> None:
        """Append one message to the history."""
        self._messages.append(message)

    def clear(self) -> None:
        """Forget everything."""
        self._messages.clear()

    def window(self) -> Window:
        """Return the messages to send to the model right now."""
        total = len(self._messages)
        if total <= self.max_messages:
            return Window(tuple(self._messages), 0)

        roles = [message.role for message in self._messages]
        pinned = {0, max((i for i, role in enumerate(roles) if role == "user"), default=0)}
        # Start from the latest exchange and extend backwards while there is room.
        start = max((i for i, role in enumerate(roles) if role != "tool"), default=0)
        for index in range(start - 1, -1, -1):
            size = total - index + sum(pin < index for pin in pinned)
            if size > self.max_messages:
                break
            if roles[index] != "tool":
                start = index
        kept = [self._messages[i] for i in sorted(pinned) if i < start] + self._messages[start:]
        return Window(tuple(kept), total - len(kept))
