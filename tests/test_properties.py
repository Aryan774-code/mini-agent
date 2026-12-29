"""Property-based tests: rules that must hold for every input, not just the examples."""

from __future__ import annotations

import dataclasses
import inspect
import itertools
import json
import math
import typing
import unicodedata
import warnings
from typing import Annotated, Any, Literal, Optional, Union

from hypothesis import assume, given
from hypothesis import strategies as st

from mini_agent import ConversationMemory, Message, ToolCall, ToolRegistry, ToolResult, tool
from mini_agent.builtins.calculator import (
    MAX_EXPRESSION_LENGTH,
    calculator,
    evaluate,
)
from mini_agent.tools import ToolError, convert, schema_for, validate
from mini_agent.trace import Trace, TraceEvent, _one_line, escape_control, render_event

# --- calculator ----------------------------------------------------------------

_NAMESPACE: dict[str, Any] = {
    "__builtins__": {},
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sqrt": math.sqrt,
    "floor": math.floor,
    "ceil": math.ceil,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
}
_PYTHON_ERRORS = (ZeroDivisionError, OverflowError, ValueError, TypeError)

_ints = st.integers(0, 60).map(str)
_floats = st.floats(0, 1000, allow_nan=False, allow_infinity=False).map(repr)
_leaves = st.one_of(_ints, _floats, st.sampled_from(["pi", "e", "tau", "0", "1", "2.5", "1e3"]))


def _grow(inner: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    binary = st.builds(
        lambda a, op, b: f"({a} {op} {b})", inner, st.sampled_from(["+", "-", "*", "/", "//", "%"]), inner
    )
    # The exponent is a small literal, so that Python's own arithmetic, which
    # the calculator is compared with, cannot be asked for an enormous power.
    power = st.builds(
        lambda a, n: f"({a} ** {n})", inner, st.sampled_from(["0", "1", "2", "3", "5", "-1", "-2", "0.5"])
    )
    unary = st.builds(lambda op, a: f"({op}{a})", st.sampled_from(["-", "+"]), inner)
    one = st.builds(
        lambda fn, a: f"{fn}({a})",
        st.sampled_from(
            ["abs", "round", "sqrt", "floor", "ceil", "log", "log10", "exp", "sin", "cos", "tan"]
        ),
        inner,
    )
    two = st.builds(
        lambda fn, a, b: f"{fn}({a}, {b})", st.sampled_from(["min", "max", "log"]), inner, inner
    )
    rounded = st.builds(lambda a, n: f"round({a}, {n})", inner, st.integers(-3, 4))
    return st.one_of(binary, power, unary, one, two, rounded)


_expressions = st.recursive(_leaves, _grow, max_leaves=8)

# Whole numbers with + - * only: nothing here can fail or reach a limit.
_tame = st.recursive(
    st.integers(0, 99).map(str),
    lambda inner: st.one_of(
        st.builds(lambda a, op, b: f"({a} {op} {b})", inner, st.sampled_from(["+", "-", "*"]), inner),
        st.builds(lambda a: f"(-{a})", inner),
    ),
    max_leaves=8,
)


def _python(expression: str) -> Any:
    return eval(expression, dict(_NAMESPACE))  # generated from the fixed grammar above


@given(_expressions)
def test_calculator_agrees_with_python_on_generated_expressions(expression: str) -> None:
    assume(len(expression) <= MAX_EXPRESSION_LENGTH)
    try:
        expected = _python(expression)
    except _PYTHON_ERRORS:
        expected = None
    try:
        actual = evaluate(expression)
    except ToolError:
        # Refusing is right when Python fails too. It is also allowed when the
        # calculator's own limits apply (results that are complex or not
        # finite), which Python does not have.
        return
    assert expected is not None, f"Python fails on {expression!r} but the calculator returned {actual!r}"
    assert type(actual) is type(expected)
    assert actual == expected
    assert math.isfinite(actual)


@given(_expressions)
def test_calculator_refuses_whatever_python_cannot_compute(expression: str) -> None:
    assume(len(expression) <= MAX_EXPRESSION_LENGTH)
    try:
        expected = _python(expression)
    except _PYTHON_ERRORS:
        expected = None
    if expected is None or isinstance(expected, complex) or not math.isfinite(expected):
        try:
            value = evaluate(expression)
        except ToolError:
            return
        raise AssertionError(f"{expression!r} should be refused, got {value!r}")


@given(_tame)
def test_calculator_never_refuses_plain_whole_number_arithmetic(expression: str) -> None:
    assume(len(expression) <= MAX_EXPRESSION_LENGTH)
    expected = _python(expression)
    assert evaluate(expression) == expected
    assert calculator.invoke({"expression": expression}) == str(expected)


@given(st.text(max_size=250))
def test_calculator_only_ever_raises_tool_error_for_any_text(text: str) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # a warning printed by the parser would be a leak
        try:
            result = evaluate(text)
        except ToolError:
            return
    assert isinstance(result, (int, float)) and not isinstance(result, bool)
    assert math.isfinite(result)


_TOKENS = [
    *"0123456789.+-*/%() eE_,xobj~^&|<>=![]{}:'\"\\\n\t",
    *["**", "//", "pi", "abs", "round", "min", "lambda", "if", "else", "for", "in", "not", "is"],
]


@given(st.lists(st.sampled_from(_TOKENS), max_size=40).map("".join))
def test_calculator_only_ever_raises_tool_error_for_expression_like_text(text: str) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        try:
            result = evaluate(text)
        except ToolError:
            return
    assert isinstance(result, (int, float)) and not isinstance(result, bool)


# --- schema generation ---------------------------------------------------------

_counter = itertools.count()
_json_leaves = st.one_of(
    st.none(), st.booleans(), st.integers(-1000, 1000), st.floats(allow_nan=False), st.text(max_size=5)
)
_json = st.recursive(
    _json_leaves,
    lambda inner: st.one_of(st.lists(inner, max_size=3), st.dictionaries(st.text(max_size=4), inner, max_size=3)),
    max_leaves=8,
)

# Each strategy yields an annotation with a strategy for JSON values that fit it.
Typed = tuple[Any, st.SearchStrategy[Any]]

_numbers = st.one_of(st.integers(-1000, 1000), st.floats(-1e6, 1e6, allow_nan=False))
_primitive: st.SearchStrategy[Typed] = st.sampled_from(
    [
        (str, st.text(max_size=5)),
        (int, st.integers(-1000, 1000)),
        (float, _numbers),
        (bool, st.booleans()),
        (Any, _json),
        (list, st.lists(_json_leaves, max_size=3)),
        (dict, st.dictionaries(st.text(max_size=3), _json_leaves, max_size=3)),
        (Literal["a", "b"], st.sampled_from(["a", "b"])),
        (Literal[1, 2, 3], st.sampled_from([1, 2, 3])),
        (Literal["x", 1, True], st.sampled_from(["x", 1, True])),
    ]
)


@st.composite
def _dataclass_of(draw: st.DrawFn, inner: st.SearchStrategy[Typed]) -> Typed:
    fields = draw(st.lists(inner, min_size=1, max_size=3))
    names = [f"f{index}" for index in range(len(fields))]
    cls = dataclasses.make_dataclass(
        f"Generated{next(_counter)}", [(name, annotation) for name, (annotation, _) in zip(names, fields)]
    )
    values = st.fixed_dictionaries({name: strategy for name, (_, strategy) in zip(names, fields)})
    return cls, values


def _containers(inner: st.SearchStrategy[Typed]) -> st.SearchStrategy[Typed]:
    def listed(item: Typed) -> Typed:
        return list[item[0]], st.lists(item[1], max_size=3)  # type: ignore[valid-type]

    def open_tuple(item: Typed) -> Typed:
        return tuple[item[0], ...], st.lists(item[1], max_size=3)  # type: ignore[valid-type]

    def pair(a: Typed, b: Typed) -> Typed:
        return tuple[a[0], b[0]], st.tuples(a[1], b[1]).map(list)  # type: ignore[valid-type]

    def mapping(item: Typed) -> Typed:
        return dict[str, item[0]], st.dictionaries(st.text(max_size=3), item[1], max_size=3)  # type: ignore[valid-type]

    def optional(item: Typed) -> Typed:
        return Optional[item[0]], st.one_of(st.none(), item[1])  # noqa: UP045

    def union(a: Typed, b: Typed) -> Typed:
        return Union[a[0], b[0]], st.one_of(a[1], b[1])  # noqa: UP007

    def described(item: Typed, text: str) -> Typed:
        return Annotated[item[0], text, ["extra", "metadata"]], item[1]

    return st.one_of(
        st.builds(listed, inner),
        st.builds(open_tuple, inner),
        st.builds(pair, inner, inner),
        st.builds(mapping, inner),
        st.builds(optional, inner),
        st.builds(union, inner, inner),
        st.builds(described, inner, st.text(min_size=1, max_size=8)),
        _dataclass_of(inner),
    )


_typed: st.SearchStrategy[Typed] = st.recursive(_primitive, _containers, max_leaves=6)


def _conforms(value: Any, annotation: Any) -> bool:
    """A slow, obvious check that a converted value is what the annotation asks for."""
    if annotation is Any:
        return True
    if annotation is None or annotation is type(None):
        return value is None
    if annotation is bool:
        return isinstance(value, bool)
    if annotation is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if annotation is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if annotation is str:
        return isinstance(value, str)
    if annotation is list:
        return isinstance(value, list)
    if annotation is dict:
        return isinstance(value, dict)
    if dataclasses.is_dataclass(annotation):
        hints = typing.get_type_hints(annotation, include_extras=True)
        return isinstance(value, annotation) and all(
            _conforms(getattr(value, name), hint) for name, hint in hints.items()
        )
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin is Annotated:
        return _conforms(value, args[0])
    if origin is Literal:
        return any(type(value) is type(option) and value == option for option in args)
    if origin is Union:
        return any(_conforms(value, option) for option in args)
    if origin is list:
        return isinstance(value, list) and all(_conforms(item, args[0]) for item in value)
    if origin is tuple and args[-1] is Ellipsis:
        return isinstance(value, tuple) and all(_conforms(item, args[0]) for item in value)
    if origin is tuple:
        return (
            isinstance(value, tuple)
            and len(value) == len(args)
            and all(_conforms(item, hint) for item, hint in zip(value, args))
        )
    if origin is dict:
        return isinstance(value, dict) and all(
            isinstance(key, str) and _conforms(item, args[1]) for key, item in value.items()
        )
    raise AssertionError(f"unexpected annotation {annotation!r}")


@given(_typed, st.data())
def test_a_generated_type_has_a_json_schema_that_accepts_its_own_values(
    typed: Typed, data: st.DataObject
) -> None:
    annotation, values = typed
    schema = schema_for(annotation)
    assert schema == schema_for(annotation)
    assert json.loads(json.dumps(schema)) == schema

    value = data.draw(values)
    before = json.dumps(value, sort_keys=True)
    validate(value, schema)
    converted = convert(value, annotation)
    assert _conforms(converted, annotation)
    assert json.dumps(value, sort_keys=True) == before  # conversion copies, never edits


@given(_typed, _json)
def test_validation_only_ever_raises_tool_error(typed: Typed, value: Any) -> None:
    annotation, _ = typed
    schema = schema_for(annotation)
    try:
        validate(value, schema)
    except ToolError as exc:
        assert str(exc).startswith("arguments")
        return
    # What validation lets through, conversion must be able to handle.
    assert _conforms(convert(value, annotation), annotation)


_UNSUPPORTED = [bytes, complex, set, frozenset[int], dict[int, str], object, type, Literal[b"x"]]


@given(_typed, st.sampled_from(_UNSUPPORTED), st.sampled_from(["list", "optional", "dict", "pair", "bare"]))
def test_an_unsupported_type_anywhere_is_a_type_error(typed: Typed, bad: Any, wrapper: str) -> None:
    good = typed[0]
    annotation = {
        "list": list[bad],
        "optional": Optional[bad],  # noqa: UP045
        "dict": dict[str, bad],
        "pair": tuple[good, bad],
        "bare": bad,
    }[wrapper]
    try:
        schema_for(annotation)
    except TypeError:
        return
    raise AssertionError(f"{annotation!r} should have no schema")


@st.composite
def _signatures(draw: st.DrawFn) -> tuple[Any, dict[str, Typed], set[str]]:
    """A function with generated parameters, their types, and which have defaults."""
    typed = draw(st.lists(_typed, max_size=4))
    names = [f"p{index}" for index in range(len(typed))]
    with_default = {name for name in names if draw(st.booleans())}
    parameters = []
    for name, (annotation, values) in zip(names, typed):
        default: Any = inspect.Parameter.empty
        if name in with_default:
            default = draw(values)
        parameters.append(
            inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, default=default, annotation=annotation)
        )

    def generated(**kwargs: Any) -> str:
        """A generated tool."""
        return json.dumps(sorted(kwargs))

    generated.__signature__ = inspect.Signature(parameters)  # type: ignore[attr-defined]
    generated.__annotations__ = {name: annotation for name, (annotation, _) in zip(names, typed)}
    return generated, dict(zip(names, typed)), with_default


@given(_signatures(), st.data())
def test_a_generated_signature_becomes_a_usable_tool(
    signature: tuple[Any, dict[str, Typed], set[str]], data: st.DataObject
) -> None:
    function, parameters, with_default = signature
    made = tool(function)
    schema = made.to_schema()

    assert json.loads(json.dumps(schema)) == schema
    assert schema["name"] == "generated" and schema["description"] == "A generated tool."
    spec = schema["input_schema"]
    assert spec["type"] == "object" and spec["additionalProperties"] is False
    assert list(spec["properties"]) == list(parameters)
    assert spec["required"] == [name for name in parameters if name not in with_default]

    # Required parameters always, optional ones sometimes.
    arguments = {
        name: data.draw(values)
        for name, (_, values) in parameters.items()
        if name not in with_default or data.draw(st.booleans())
    }
    assert made.invoke(arguments) == json.dumps(sorted(arguments))

    registry = ToolRegistry([made])
    extra = registry.execute(ToolCall("1", "generated", {**arguments, "surprise": 1}))
    assert extra.is_error and extra.content == "arguments: unexpected argument 'surprise'"
    for name in spec["required"]:
        short = {key: value for key, value in arguments.items() if key != name}
        missing = registry.execute(ToolCall("2", "generated", short))
        assert missing.is_error and missing.content == f"arguments: missing required argument {name!r}"


@given(_signatures(), st.dictionaries(st.sampled_from(["p0", "p1", "p2", "other"]), _json, max_size=4))
def test_executing_a_generated_tool_with_any_arguments_never_raises(
    signature: tuple[Any, dict[str, Typed], set[str]], arguments: dict[str, Any]
) -> None:
    registry = ToolRegistry([tool(signature[0])])
    result = registry.execute(ToolCall("1", "generated", arguments))
    assert isinstance(result, ToolResult) and isinstance(result.content, str) and result.content


# --- the memory window ---------------------------------------------------------


@st.composite
def _conversations(draw: st.DrawFn) -> list[Message]:
    """Histories shaped like the ones the agent loop writes, over one or more runs."""
    messages: list[Message] = []
    calls = itertools.count(1)
    for run in range(draw(st.integers(1, 4))):
        messages.append(Message("user", f"task {run}"))
        for _ in range(draw(st.integers(0, 6))):
            ids = [f"call_{next(calls)}" for _ in range(draw(st.integers(1, 3)))]
            messages.append(Message("assistant", "", tuple(ToolCall(i, "t", {}) for i in ids)))
            messages.append(Message("tool", tool_results=tuple(ToolResult(i, "t", "ok") for i in ids)))
        if draw(st.booleans()):
            messages.append(Message("assistant", f"answer {run}"))
    return messages


def _window_of(messages: list[Message], limit: int) -> tuple[ConversationMemory, Any]:
    memory = ConversationMemory(limit)
    for message in messages:
        memory.add(message)
    return memory, memory.window()


def _is_subsequence(part: tuple[Message, ...], whole: list[Message]) -> bool:
    remaining = iter(whole)
    return all(any(item is candidate for candidate in remaining) for item in part)


@given(_conversations(), st.integers(2, 12))
def test_the_window_never_drops_the_task_and_never_exceeds_its_limit(
    messages: list[Message], limit: int
) -> None:
    memory, window = _window_of(messages, limit)
    kept = window.messages

    # Nothing is invented or reordered, and the count of dropped messages is right.
    assert _is_subsequence(kept, messages)
    assert window.dropped == len(messages) - len(kept)
    assert window.truncated == (window.dropped > 0)
    assert memory.messages == tuple(messages)

    # The original task and the current task are always there.
    assert kept[0] is messages[0]
    latest_task = [m for m in messages if m.role == "user"][-1]
    assert any(m is latest_task for m in kept)

    # The latest exchange is whole.
    exchange_start = max(i for i, m in enumerate(messages) if m.role != "tool")
    latest_exchange = messages[exchange_start:]
    assert list(kept[-len(latest_exchange) :]) == latest_exchange

    # The limit is only passed when the pinned tasks and the latest exchange
    # alone are already larger than it.
    pinned = {id(messages[0]), id(latest_task)} - {id(m) for m in latest_exchange}
    assert len(kept) <= max(limit, len(pinned) + len(latest_exchange))
    if len(messages) <= limit:
        assert kept == tuple(messages)

    # A tool result never appears without the call it answers, directly before it.
    for index, message in enumerate(kept):
        if message.role == "tool":
            assert index > 0 and kept[index - 1].role == "assistant"
            asked = [call.id for call in kept[index - 1].tool_calls]
            assert [result.call_id for result in message.tool_results] == asked


def _slow_window(messages: list[Message], limit: int) -> list[Message]:
    """The policy written the obvious way: try every starting point, earliest first."""
    if len(messages) <= limit:
        return list(messages)
    pinned = {0, max(i for i, m in enumerate(messages) if m.role == "user")}
    starts = [i for i, m in enumerate(messages) if m.role != "tool"]
    for start in starts:
        kept = [messages[i] for i in sorted(pinned) if i < start] + messages[start:]
        if len(kept) <= limit:
            return kept
    start = starts[-1]  # nothing fits: the latest exchange is sent anyway
    return [messages[i] for i in sorted(pinned) if i < start] + messages[start:]


@given(_conversations(), st.integers(2, 12))
def test_the_window_agrees_with_a_slow_obvious_implementation(
    messages: list[Message], limit: int
) -> None:
    _, window = _window_of(messages, limit)
    expected = _slow_window(messages, limit)
    assert len(window.messages) == len(expected)
    assert all(kept is wanted for kept, wanted in zip(window.messages, expected))


@given(st.lists(st.sampled_from(["user", "assistant", "tool"]), max_size=30), st.integers(2, 10))
def test_the_window_never_raises_for_any_sequence_of_roles(roles: list[str], limit: int) -> None:
    memory = ConversationMemory(limit)
    for role in roles:
        memory.add(Message(role))  # type: ignore[arg-type]
    window = memory.window()
    assert window.dropped == len(roles) - len(window.messages) >= 0
    assert _is_subsequence(window.messages, list(memory.messages))


# --- output truncation ---------------------------------------------------------


@given(st.text(max_size=300), st.integers(0, 200))
def test_capped_output_is_a_prefix_plus_an_honest_notice(text: str, limit: int) -> None:
    capped = ToolRegistry(max_output_chars=limit)._capped(text)
    if len(text) <= limit:
        assert capped == text
        return
    notice = f"\n... [truncated {len(text) - limit} characters]"
    assert capped == text[:limit] + notice
    assert len(capped) <= limit + len(notice)


@given(st.text(max_size=300), st.integers(0, 100), st.sampled_from(["return", "tool_error", "raise", "unknown", "invalid"]))
def test_every_kind_of_result_respects_the_output_limit(text: str, limit: int, how: str) -> None:
    @tool
    def echo(text: str) -> str:
        """Return, refuse or crash with ``text``."""
        if how == "tool_error":
            raise ToolError(text)
        if how == "raise":
            raise RuntimeError(text)
        return text

    registry = ToolRegistry([echo], max_output_chars=limit)
    call = {
        "unknown": ToolCall("1", "echo" + "x" * len(text), {}),
        "invalid": ToolCall("1", "echo", {"text": [text]}),
    }.get(how, ToolCall("1", "echo", {"text": text}))
    result = registry.execute(call)

    assert result.is_error == (how != "return")
    if result.is_error:
        assert result.content  # an error always gives the model something to read
    body, marker, tail = result.content.partition("\n... [truncated ")
    if marker and tail.endswith(" characters]") and tail[: -len(" characters]")].isdigit():
        assert len(body) <= limit or body == text  # a tool may itself return the marker text
    else:
        assert len(result.content) <= max(limit, 1) or how == "return" and not text


# --- control characters --------------------------------------------------------

_BIDI = {0x2028, 0x2029, *range(0x202A, 0x202F), *range(0x2066, 0x206A)}


def _is_unsafe(char: str) -> bool:
    return (unicodedata.category(char) == "Cc" and char not in "\n\t") or ord(char) in _BIDI


_NASTY = ["\x1b", "\r", "\x00", "\x7f", "\x9b", "\u202e", "\u2066", "\u2028", "\n", "\t", "\\", "[2J"]
_nasty_text = st.lists(st.one_of(st.characters(), st.sampled_from(_NASTY)), max_size=40).map("".join)


@given(_nasty_text)
def test_escaping_leaves_no_control_character_and_changes_nothing_else(text: str) -> None:
    escaped = escape_control(text)
    assert not any(_is_unsafe(char) for char in escaped)
    assert escape_control(escaped) == escaped  # idempotent
    if not any(_is_unsafe(char) for char in text):
        assert escaped == text
    # Safe characters survive in order: removing the escapes' own characters
    # from both sides is not needed, the kept characters are simply a subsequence.
    kept = [char for char in text if not _is_unsafe(char)]
    remaining = iter(escaped)
    assert all(char in remaining for char in kept)
    assert "\n" not in _one_line(text) and not any(_is_unsafe(char) for char in _one_line(text))


@given(st.integers(0, 0x10FFFF).map(chr))
def test_escaping_one_character_is_exact(char: str) -> None:
    escaped = escape_control(char)
    if not _is_unsafe(char):
        assert escaped == char
    elif ord(char) <= 0xFF:
        assert escaped == f"\\x{ord(char):02x}"
    else:
        assert escaped == f"\\u{ord(char):04x}"


_event_kinds = st.sampled_from(["task", "model", "tool_call", "approval", "tool_result", "error", "finish"])


@given(st.lists(st.tuples(st.integers(0, 5), _event_kinds, _nasty_text, _nasty_text), max_size=8), st.booleans())
def test_a_rendered_trace_never_contains_a_control_character(
    events: list[tuple[int, str, str, str]], flag: bool
) -> None:
    trace = Trace()
    for step, kind, a, b in events:
        data: dict[str, Any] = {
            "task": {"task": a},
            "model": {"text": a, "tool_calls": [b], "stop_reason": b, "dropped": int(flag)},
            "tool_call": {"id": a, "name": b, "arguments": {a: b, "nested": [a, {b: a}]}},
            "approval": {"id": a, "name": b, "approved": flag, "reason": a},
            "tool_result": {"id": a, "name": b, "content": a, "is_error": flag},
            "error": {"message": a},
            "finish": {"stopped": a, "steps": step, "output": b, "usage": {a: 1}},
        }[kind]
        trace.add(step, kind, **data)  # type: ignore[arg-type]

    rendered = trace.render()
    assert not any(_is_unsafe(char) for char in rendered)

    # Rendering one event at a time, as the command line does, gives the same text.
    lines: list[str] = []
    previous = 0
    for event in trace.events:
        lines.extend(render_event(event, previous))
        if event.kind not in ("task", "finish"):
            previous = event.step
    assert "\n".join(lines) == rendered

    # The JSON Lines form holds the unaltered data, one event per line.
    records = [json.loads(line) for line in trace.to_jsonl().splitlines()]
    assert len(records) == len(trace.events)
    for record, event in zip(records, trace.events):
        assert isinstance(event, TraceEvent)
        for key, value in event.data.items():
            assert record[key] == value
