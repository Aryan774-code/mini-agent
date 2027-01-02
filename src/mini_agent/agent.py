"""The agent loop.

One run is a loop of at most ``max_steps`` iterations:

1. send the system prompt, the conversation so far and the tool definitions to
   the model;
2. if the model answered without asking for tools, stop;
3. otherwise execute every requested tool call, append the results to the
   conversation, and go back to 1.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field

from .approval import Approver, Decision, failures
from .memory import ConversationMemory
from .models.base import Model, ModelError
from .tools import ToolRegistry
from .trace import Trace, TraceEvent
from .types import Message, ModelRequest, ModelResponse, ToolCall, ToolResult

DEFAULT_SYSTEM_PROMPT = (
    "You are a careful assistant that can call tools. Use a tool when it helps, "
    "read its result, and give a short final answer when you are done."
)

_NORMAL_STOPS = frozenset({"end_turn", "stop_sequence"})


def _checked_usage(response: object) -> dict[str, int]:
    """Return the usage counts of a model's reply, after checking the reply's shape.

    Raises:
        ModelError: if ``response`` is not a well-formed :class:`ModelResponse`.
            A custom model can return anything; the loop must not crash on it.
    """
    if not isinstance(response, ModelResponse):
        raise ModelError(f"malformed response: got {type(response).__name__}, not a ModelResponse")
    if not isinstance(response.text, str) or not isinstance(response.stop_reason, str):
        raise ModelError("malformed response: text and stop_reason must be strings")
    for call in response.tool_calls:
        if not (
            isinstance(call, ToolCall) and isinstance(call.id, str) and isinstance(call.name, str)
        ):
            raise ModelError("malformed response: tool_calls must hold ToolCall objects")
    try:
        return {str(key): int(value) for key, value in response.usage.items()}
    except (AttributeError, TypeError, ValueError, OverflowError) as exc:
        raise ModelError("malformed response: usage must map names to whole numbers") from exc


@dataclass
class AgentResult:
    """The outcome of one :meth:`Agent.run` call.

    ``stopped`` is ``"completed"`` on success. Otherwise it says why the run
    ended early: ``"max_steps"``, ``"model_error"``, ``"tool_calls_not_run"``
    (the model asked for tools on a turn it also declared finished), or the
    model's own stop reason (for example ``"max_tokens"`` or ``"refusal"``).

    A run stopped by Ctrl-C returns no result: :meth:`Agent.run` re-raises the
    ``KeyboardInterrupt`` after recording a ``finish`` event whose ``stopped``
    is ``"interrupted"``.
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
        on_event: Called with every :class:`~mini_agent.trace.TraceEvent` as it
            happens, for showing progress while the run is still going.
        parallel_tools: How many tool calls of one model turn may run at the
            same time. The default, 1, runs them one after another. With a
            higher number, calls that need no approval run in a thread pool,
            so those tools must be safe to call from several threads. Calls
            that need approval are still asked about and run one at a time.
            Results always go back to the model in call order.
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
        on_event: Callable[[TraceEvent], None] | None = None,
        parallel_tools: int = 1,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps must be at least 1")
        if parallel_tools < 1:
            raise ValueError("parallel_tools must be at least 1")
        self.model = model
        self.registry = registry if registry is not None else ToolRegistry()
        self.system = system
        self.max_steps = max_steps
        self.memory = memory if memory is not None else ConversationMemory()
        self.approver = approver
        self.on_event = on_event
        self.parallel_tools = parallel_tools

    def run(self, task: str) -> AgentResult:
        """Work on ``task`` until the model finishes or a limit is reached."""
        trace = Trace(on_event=self.on_event)
        usage: dict[str, int] = {}
        trace.add(0, "task", task=task)
        self.memory.add(Message("user", task))
        last_text = ""

        def finish(stopped: str, steps: int, error: str | None = None) -> AgentResult:
            trace.add(steps, "finish", stopped=stopped, steps=steps, output=last_text, usage=usage)
            return AgentResult(last_text, stopped, steps, trace, usage, error)

        step = 0
        try:
            for step in range(1, self.max_steps + 1):
                window = self.memory.window()
                request = ModelRequest(
                    system=self.system,
                    messages=window.messages,
                    tools=self.registry.tools(),
                    history_truncated=window.truncated,
                )
                started = time.perf_counter()
                try:
                    response = self.model.generate(request)
                    step_usage = _checked_usage(response)
                except failures(exits=False) as exc:  # any model failure ends the run cleanly
                    message = f"{type(exc).__name__}: {exc}"
                    trace.add(step, "error", message=message)
                    return finish("model_error", step, message)
                model_seconds = time.perf_counter() - started

                for key, value in step_usage.items():
                    usage[key] = usage.get(key, 0) + value
                last_text = response.text or last_text
                trace.add(
                    step,
                    "model",
                    text=response.text,
                    tool_calls=[call.name for call in response.tool_calls],
                    stop_reason=response.stop_reason,
                    dropped=window.dropped,
                    duration=model_seconds,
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
                    finished = response.stop_reason in _NORMAL_STOPS
                    if not response.tool_calls:
                        return finish("completed" if finished else response.stop_reason, step)
                    # Never drop tool calls silently: say so in the trace, and do not
                    # report the run as completed when work the model asked for was
                    # not done.
                    names = ", ".join(call.name for call in response.tool_calls)
                    message = (
                        f"{len(response.tool_calls)} tool call(s) not run because the turn "
                        f"stopped with {response.stop_reason!r} instead of 'tool_use': {names}"
                    )
                    trace.add(step, "error", message=message)
                    return finish("tool_calls_not_run" if finished else response.stop_reason, step, message)

                if not response.tool_calls:
                    message = "Model stopped for tool use but requested no tools"
                    trace.add(step, "error", message=message)
                    return finish("model_error", step, message)

                results = self._run_tools(step, response.tool_calls, trace)
                # The turn is stored together with its results, so an interrupt while a
                # tool runs cannot leave an unanswered call in memory. All results go
                # back in a single message, in call order.
                self.memory.add(
                    Message("assistant", response.text, response.tool_calls, raw=response.raw)
                )
                self.memory.add(Message("tool", tool_results=tuple(results)))
        except KeyboardInterrupt:
            # Record the interrupt, so a live display and a trace file both end
            # with a finish event, then let it carry on up to the caller.
            trace.add(step, "error", message="Interrupted")
            finish("interrupted", step)
            raise

        return finish("max_steps", self.max_steps)

    # -- tool execution ----------------------------------------------------------

    def _timed(self, call: ToolCall, decision: Decision | None = None) -> tuple[ToolResult, float]:
        started = time.perf_counter()
        result = self.registry.execute(call, decision)
        return result, time.perf_counter() - started

    def _review(self, step: int, call: ToolCall, trace: Trace) -> Decision | None:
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
        return decision

    @staticmethod
    def _record(step: int, trace: Trace, result: ToolResult, seconds: float) -> None:
        trace.add(
            step,
            "tool_result",
            id=result.call_id,
            name=result.name,
            content=result.content,
            is_error=result.is_error,
            duration=seconds,
        )

    def _run_tools(self, step: int, calls: tuple[ToolCall, ...], trace: Trace) -> list[ToolResult]:
        """Execute the calls of one model turn and return their results in call order."""
        free = [call for call in calls if not self.registry.needs_approval(call)]
        if self.parallel_tools == 1 or len(free) < 2:
            results = []
            for call in calls:
                trace.add(step, "tool_call", id=call.id, name=call.name, arguments=call.arguments)
                result, seconds = self._timed(call, self._review(step, call, trace))
                self._record(step, trace, result, seconds)
                results.append(result)
            return results

        # Calls that need no approval start in the pool straight away. Calls
        # that do are asked about and run here, one at a time, meanwhile. The
        # trace is only written from this thread: first every call, then every
        # result, both in call order.
        outcomes: dict[int, tuple[ToolResult, float]] = {}
        pending: dict[int, Future[tuple[ToolResult, float]]] = {}
        pool = ThreadPoolExecutor(
            max_workers=min(self.parallel_tools, len(free)), thread_name_prefix="mini-agent-tool"
        )
        try:
            for index, call in enumerate(calls):
                trace.add(step, "tool_call", id=call.id, name=call.name, arguments=call.arguments)
                if not self.registry.needs_approval(call):
                    pending[index] = pool.submit(self._timed, call)
            for index, call in enumerate(calls):
                if index not in pending:
                    outcomes[index] = self._timed(call, self._review(step, call, trace))
            for index, future in pending.items():
                outcomes[index] = future.result()
        finally:
            # After an interrupt, do not wait for tools that are still running.
            pool.shutdown(wait=len(outcomes) == len(calls), cancel_futures=True)
        results = []
        for index in range(len(calls)):
            result, seconds = outcomes[index]
            self._record(step, trace, result, seconds)
            results.append(result)
        return results
