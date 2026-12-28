"""The agent loop.

One run is a loop of at most ``max_steps`` iterations:

1. send the system prompt, the conversation so far and the tool definitions to
   the model;
2. if the model answered without asking for tools, stop;
3. otherwise execute every requested tool call, append the results to the
   conversation, and go back to 1.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .approval import Approver
from .memory import ConversationMemory
from .models.base import Model
from .tools import ToolRegistry
from .trace import Trace
from .types import Message, ModelRequest

DEFAULT_SYSTEM_PROMPT = (
    "You are a careful assistant that can call tools. Use a tool when it helps, "
    "read its result, and give a short final answer when you are done."
)

_NORMAL_STOPS = frozenset({"end_turn", "stop_sequence"})


@dataclass
class AgentResult:
    """The outcome of one :meth:`Agent.run` call.

    ``stopped`` is ``"completed"`` on success. Otherwise it says why the run
    ended early: ``"max_steps"``, ``"model_error"``, or the model's own stop
    reason (for example ``"max_tokens"`` or ``"refusal"``).
    """

    output: str
    stopped: str
    steps: int
    trace: Trace
    usage: dict[str, int] = field(default_factory=dict)
    error: str | None = None

    @property
    def ok(self) -> bool:
        """True when the model finished on its own."""
        return self.stopped == "completed"


class Agent:
    """Runs a model in a loop, executing the tools it asks for.

    Args:
        model: Anything implementing the :class:`~mini_agent.models.base.Model` protocol.
        registry: Tools the model may call. Defaults to no tools.
        system: System prompt sent on every step.
        max_steps: Maximum number of model calls per run.
        memory: Conversation store; pass one in to continue an earlier conversation.
        approver: Asked before each call to a tool marked ``requires_approval``.
            Without one, those calls are denied.
    """

    def __init__(
        self,
        model: Model,
        registry: ToolRegistry | None = None,
        *,
        system: str = DEFAULT_SYSTEM_PROMPT,
        max_steps: int = 8,
        memory: ConversationMemory | None = None,
        approver: Approver | None = None,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps must be at least 1")
        self.model = model
        self.registry = registry if registry is not None else ToolRegistry()
        self.system = system
        self.max_steps = max_steps
        self.memory = memory if memory is not None else ConversationMemory()
        self.approver = approver

    def run(self, task: str) -> AgentResult:
        """Work on ``task`` until the model finishes or a limit is reached."""
        trace = Trace()
        usage: dict[str, int] = {}
        trace.add(0, "task", task=task)
        self.memory.add(Message("user", task))
        last_text = ""

        def finish(stopped: str, steps: int, error: str | None = None) -> AgentResult:
            trace.add(steps, "finish", stopped=stopped, steps=steps, output=last_text, usage=usage)
            return AgentResult(last_text, stopped, steps, trace, usage, error)

        for step in range(1, self.max_steps + 1):
            window = self.memory.window()
            request = ModelRequest(
                system=self.system,
                messages=window.messages,
                tools=self.registry.tools(),
                history_truncated=window.truncated,
            )
            try:
                response = self.model.generate(request)
            except Exception as exc:  # any model failure ends the run cleanly
                message = f"{type(exc).__name__}: {exc}"
                trace.add(step, "error", message=message)
                return finish("model_error", step, message)

            for key, value in response.usage.items():
                usage[key] = usage.get(key, 0) + int(value)
            last_text = response.text or last_text
            trace.add(
                step,
                "model",
                text=response.text,
                tool_calls=[call.name for call in response.tool_calls],
                stop_reason=response.stop_reason,
                dropped=window.dropped,
            )

            if response.stop_reason != "tool_use":
                # Tool calls on a turn that did not stop for tool use (cut off by
                # max_tokens, refused, ...) may be incomplete, so they are never
                # run and are not kept in memory.
                self.memory.add(
                    Message(
                        "assistant",
                        response.text,
                        raw=None if response.tool_calls else response.raw,
                    )
                )
                stopped = "completed" if response.stop_reason in _NORMAL_STOPS else response.stop_reason
                return finish(stopped, step)

            if not response.tool_calls:
                message = "Model stopped for tool use but requested no tools"
                trace.add(step, "error", message=message)
                return finish("model_error", step, message)

            results = []
            for call in response.tool_calls:
                trace.add(step, "tool_call", id=call.id, name=call.name, arguments=call.arguments)
                decision = self.registry.review(call, self.approver)
                if decision is not None:
                    trace.add(
                        step,
                        "approval",
                        id=call.id,
                        name=call.name,
                        approved=decision.approved,
                        reason=decision.reason,
                    )
                result = self.registry.execute(call, decision)
                trace.add(
                    step,
                    "tool_result",
                    id=call.id,
                    name=call.name,
                    content=result.content,
                    is_error=result.is_error,
                )
                results.append(result)
            # The turn is stored together with its results, so an interrupt while a
            # tool runs cannot leave an unanswered call in memory. All results go
            # back in a single message, in call order.
            self.memory.add(
                Message("assistant", response.text, response.tool_calls, raw=response.raw)
            )
            self.memory.add(Message("tool", tool_results=tuple(results)))

        return finish("max_steps", self.max_steps)
