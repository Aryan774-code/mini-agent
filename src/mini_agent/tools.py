"""Tools: turning plain Python functions into things a model can call.

The :func:`tool` decorator inspects a function's type hints and docstring and
builds the JSON Schema a model needs in order to call it. :class:`ToolRegistry`
holds the tools an agent may use and executes calls safely, turning every
failure into an error result the model can read and react to.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import re
import types
import typing
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Union, overload

from .approval import Approver, Decision, decide, failures
from .types import ToolCall, ToolResult

DEFAULT_MAX_OUTPUT_CHARS = 4000
_OUTPUT_LIMIT = ContextVar("output_limit", default=DEFAULT_MAX_OUTPUT_CHARS)
_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PRIMITIVES: dict[type, str] = {str: "string", int: "integer", float: "number", bool: "boolean"}
_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list, tuple),
    "object": (dict,),
    "null": (type(None),),
}


class ToolError(Exception):
    """Raised by a tool (or by argument validation) to report a clean failure.

    The message is shown to the model, so it should say what went wrong and,
    where possible, how to fix the call.
    """


def output_limit() -> int:
    """How many characters of its result the running tool gets through to the model.

    That is the ``max_output_chars`` of the registry that runs the tool, or the
    default when the tool is called directly. A tool that says at the end of
    its result that there is more has to stay below it, or the cut removes that.
    """
    return _OUTPUT_LIMIT.get()


# --- JSON Schema from type hints ---------------------------------------------


def schema_for(annotation: Any, _parents: tuple[type, ...] = ()) -> dict[str, Any]:
    """Return the JSON Schema for one Python type annotation.

    Supported: ``str``, ``int``, ``float``, ``bool``, ``list[T]``,
    ``tuple[T, ...]``, ``tuple[A, B]``, ``dict[str, T]``, ``Literal[...]``,
    ``Optional[T]`` / ``T | None``, other unions, ``Annotated[T, "description"]``
    and dataclasses built from any of these. ``Any`` or a missing annotation
    produces an unconstrained schema.

    Raises:
        TypeError: for annotations that have no JSON equivalent, including
            dataclasses that contain themselves.
    """
    if annotation is inspect.Parameter.empty or annotation is Any:
        return {}
    if annotation is None or annotation is type(None):
        return {"type": "null"}
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)

    if origin is Annotated:
        schema = schema_for(args[0], _parents)
        description = next((meta for meta in args[1:] if isinstance(meta, str)), None)
        return {**schema, "description": description} if description else schema

    # Only a plain class can be a primitive. Looking any annotation up in the
    # table would hash it, and list[Annotated[str, [...]]] cannot be hashed.
    if isinstance(annotation, type) and annotation in _PRIMITIVES:
        return {"type": _PRIMITIVES[annotation]}
    if _is_dataclass_type(annotation):
        if annotation in _parents:
            raise TypeError(f"Recursive dataclasses are not supported: {annotation.__name__}")
        return _dataclass_schema(annotation, (*_parents, annotation))

    if origin is Literal:
        kinds = {_PRIMITIVES.get(type(value)) for value in args}
        if None in kinds:
            raise TypeError(f"Literal values must be str, int, float or bool: {annotation!r}")
        schema = {"enum": list(args)}
        if len(kinds) == 1:
            schema["type"] = kinds.pop()
        return schema

    if origin in (Union, types.UnionType):
        return {"anyOf": [schema_for(arg, _parents) for arg in args]}

    if annotation in (list, tuple) or origin in (list, tuple, Sequence):
        schema = {"type": "array"}
        if origin is tuple and args and args[-1] is not Ellipsis:
            # A fixed-length tuple: one schema per position.
            items = [schema_for(arg, _parents) for arg in args]
            return {**schema, "prefixItems": items, "minItems": len(items), "maxItems": len(items)}
        if args and args[0] is not Ellipsis:
            schema["items"] = schema_for(args[0], _parents)
        return schema

    if annotation is dict or origin in (dict, Mapping):
        if args and args[0] is not str:
            raise TypeError(f"dict keys must be str to be valid JSON: {annotation!r}")
        schema = {"type": "object"}
        if len(args) == 2:
            schema["additionalProperties"] = schema_for(args[1], _parents)
        return schema

    raise TypeError(f"Cannot build a JSON schema for type {annotation!r}")


def _is_dataclass_type(annotation: Any) -> bool:
    return isinstance(annotation, type) and dataclasses.is_dataclass(annotation)


def _hints(target: Any) -> dict[str, Any]:
    return typing.get_type_hints(target, include_extras=True)


def _dataclass_schema(cls: type, parents: tuple[type, ...]) -> dict[str, Any]:
    """Schema for the constructor arguments of a dataclass."""
    # @dataclass writes a "Name(field: type)" docstring when there is none.
    doc = cls.__dict__.get("__doc__") or ""
    summary, doc_fields = _parse_docstring("" if doc.startswith(f"{cls.__name__}(") else doc)
    schema = _object_schema(cls, _hints(cls), doc_fields, parents)
    return {**schema, "description": summary} if summary else schema


def _has_own_description(annotation: Any) -> bool:
    if typing.get_origin(annotation) is not Annotated:
        return False
    return any(isinstance(meta, str) for meta in typing.get_args(annotation)[1:])


def _object_schema(
    target: Callable[..., Any],
    hints: Mapping[str, Any],
    docs: Mapping[str, str],
    parents: tuple[type, ...] = (),
) -> dict[str, Any]:
    """Schema for calling ``target`` (a function or a dataclass) with keyword arguments."""
    label = getattr(target, "__name__", repr(target))
    properties: dict[str, Any] = {}
    required: list[str] = []
    for name, param in inspect.signature(target).parameters.items():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            raise TypeError(f"Tool {label!r} cannot use *args or **kwargs")
        if param.kind is param.POSITIONAL_ONLY:
            raise TypeError(f"Tool {label!r} cannot use positional-only parameters ({name!r})")
        annotation = hints.get(name, param.annotation)
        schema = dict(schema_for(annotation, parents))
        if name in docs and not _has_own_description(annotation):
            schema["description"] = docs[name]
        if param.default is param.empty:
            required.append(name)
        elif param.default is not None:
            try:
                # The round trip turns tuples into lists and drops shared references.
                schema["default"] = json.loads(
                    json.dumps(param.default, default=_plain_dataclass, allow_nan=False)
                )
            except (TypeError, ValueError):
                pass  # optional, but the default itself has no JSON form
        properties[name] = schema

    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _plain_dataclass(value: Any) -> dict[str, Any]:
    """``json.dumps`` hook: a dataclass instance as a dict of its fields."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {item.name: getattr(value, item.name) for item in dataclasses.fields(value)}
    raise TypeError(f"{type(value).__name__} is not JSON serialisable")


_ARG_SECTIONS = frozenset({"Args:", "Arguments:", "Parameters:", "Attributes:"})
_OTHER_SECTIONS = frozenset(
    {"Returns:", "Return:", "Raises:", "Yields:", "Yield:", "Example:", "Examples:"}
)
_ARG_ENTRY = re.compile(r"^(\w+)\s*(?:\([^)]*\))?:\s*(.*)$")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _parse_docstring(doc: str | None) -> tuple[str, dict[str, str]]:
    """Split a docstring into its description and Google-style ``Args:`` / ``Attributes:`` entries.

    The description is everything before the first section heading (``Args:``,
    ``Returns:``, ``Raises:`` ...): lines of a paragraph are joined with spaces
    and paragraphs are separated by a blank line.
    """
    if not doc:
        return "", {}
    lines = inspect.cleandoc(doc).splitlines()

    paragraphs: list[list[str]] = [[]]
    for line in lines:
        stripped = line.strip()
        if stripped in _ARG_SECTIONS or stripped in _OTHER_SECTIONS:
            break
        if stripped:
            paragraphs[-1].append(stripped)
        elif paragraphs[-1]:
            paragraphs.append([])
    description = "\n\n".join(" ".join(part) for part in paragraphs if part)

    params: dict[str, str] = {}
    header_indent: int | None = None  # indent of the "Args:" line while inside the section
    entry_indent: int | None = None  # indent of the first entry below it
    current: str | None = None
    for line in lines:
        stripped = line.strip()
        if header_indent is None:
            if stripped in _ARG_SECTIONS:
                header_indent, entry_indent, current = _indent(line), None, None
            continue
        if not stripped:
            continue
        indent = _indent(line)
        if indent <= header_indent:
            # Back at the heading's level: the section is over. It may be
            # followed directly by another argument section.
            header_indent = _indent(line) if stripped in _ARG_SECTIONS else None
            entry_indent, current = None, None
            continue
        if entry_indent is None:
            entry_indent = indent
        # Only a line at the entry indent can start a new argument. A deeper
        # line continues the current one, even if it looks like "word: text".
        match = _ARG_ENTRY.match(stripped) if indent <= entry_indent else None
        if match:
            current = match.group(1)
            params[current] = match.group(2)
        elif current:
            params[current] = f"{params[current]} {stripped}".strip()
    return description, params


def build_parameters_schema(fn: Callable[..., Any]) -> dict[str, Any]:
    """Build the ``object`` schema describing ``fn``'s keyword arguments."""
    _, doc_params = _parse_docstring(fn.__doc__)
    return _object_schema(fn, _hints(fn), doc_params)


# --- argument validation -----------------------------------------------------


def validate(value: Any, schema: Mapping[str, Any], path: str = "arguments") -> None:
    """Check ``value`` against the subset of JSON Schema that :func:`schema_for` emits.

    Raises:
        ToolError: describing the first mismatch found.
    """
    if "anyOf" in schema:
        details = []
        for option in schema["anyOf"]:
            try:
                validate(value, option, path)
                return
            except ToolError as exc:
                # Explain only the options the value was plausibly meant for.
                if option.get("type") in ("array", "object") and _has_type(value, option["type"]):
                    details.append(str(exc))
        message = f"{path}: {value!r} does not match any allowed type"
        raise ToolError(f"{message} ({'; '.join(details)})" if details else message)

    expected = schema.get("type")
    if expected and not _has_type(value, expected):
        raise ToolError(f"{path}: expected {expected}, got {type(value).__name__}")

    if "enum" in schema and not any(_same_literal(value, item) for item in schema["enum"]):
        raise ToolError(f"{path}: must be one of {schema['enum']}, got {value!r}")

    if expected == "array":
        prefix = schema.get("prefixItems")
        if prefix is not None and len(value) != len(prefix):
            raise ToolError(f"{path}: expected {len(prefix)} item(s), got {len(value)}")
        for index, item in enumerate(value):
            if prefix is not None:
                validate(item, prefix[index], f"{path}[{index}]")
            elif "items" in schema:
                validate(item, schema["items"], f"{path}[{index}]")

    if expected == "object":
        properties = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in value:
                raise ToolError(f"{path}: missing required argument {name!r}")
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                validate(item, properties[key], f"{path}.{key}")
            elif extra is False:
                raise ToolError(f"{path}: unexpected argument {key!r}")
            elif isinstance(extra, Mapping):
                validate(item, extra, f"{path}.{key}")


def _has_type(value: Any, expected: str) -> bool:
    # bool is a subclass of int in Python but not in JSON.
    if isinstance(value, bool) and expected in ("integer", "number"):
        return False
    return isinstance(value, _JSON_TYPES[expected])


def _same_literal(value: Any, option: Any) -> bool:
    """Equality that does not confuse ``True`` with ``1``."""
    return isinstance(value, bool) == isinstance(option, bool) and bool(value == option)


# --- argument conversion -----------------------------------------------------


def convert(value: Any, annotation: Any, path: str = "arguments") -> Any:
    """Turn a JSON value that passed :func:`validate` into what ``annotation`` asks for.

    Objects become dataclass instances and arrays become tuples where the type
    hint says so. For a union, the first member the value validates against
    wins. Containers are always copied, so a tool that modifies its arguments
    does not rewrite the conversation history or the trace.

    Raises:
        ToolError: if a dataclass rejects its values, for example with a
            ``ValueError`` in ``__post_init__``.
    """
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)

    if origin is Annotated:
        return convert(value, args[0], path)
    if origin in (Union, types.UnionType):
        for option in args:
            try:
                validate(value, schema_for(option), path)
            except ToolError:
                continue
            return convert(value, option, path)
        return value

    if _is_dataclass_type(annotation) and isinstance(value, Mapping):
        hints = _hints(annotation)
        fields = {
            key: convert(item, hints.get(key, Any), f"{path}.{key}") for key, item in value.items()
        }
        try:
            return annotation(**fields)
        except (ToolError, TypeError, ValueError) as exc:
            raise ToolError(f"{path}: {exc}") from exc

    if isinstance(value, (list, tuple)):
        if annotation is tuple or origin is tuple:
            fixed = bool(args) and args[-1] is not Ellipsis
            item_hints = args if fixed else (args[:1] or (Any,)) * len(value)
            return tuple(
                convert(item, hint, f"{path}[{index}]")
                for index, (item, hint) in enumerate(zip(value, item_hints))
            )
        hint = args[0] if origin in (list, Sequence) else Any
        return [convert(item, hint, f"{path}[{index}]") for index, item in enumerate(value)]
    if isinstance(value, dict):
        hint = args[1] if origin in (dict, Mapping) and len(args) == 2 else Any
        return {key: convert(item, hint, f"{path}.{key}") for key, item in value.items()}
    return value


def _to_text(result: Any) -> str:
    """A tool's return value as text: strings unchanged, anything else as JSON if possible."""
    if isinstance(result, str):
        return result

    def fallback(value: Any) -> Any:
        try:
            return _plain_dataclass(value)
        except TypeError:
            return str(value)

    try:
        return json.dumps(result, ensure_ascii=False, default=fallback)
    except (TypeError, ValueError, RecursionError):
        # Tuple keys, circular references, ... The tool did run, so report what
        # it returned rather than claiming that it failed.
        return str(result)


# --- Tool and registry -------------------------------------------------------


@dataclass(frozen=True)
class Tool:
    """A callable plus the metadata a model needs to use it.

    ``hints`` holds the type hints used to convert arguments; :func:`tool` fills
    it in. ``requires_approval`` makes the registry refuse to run the tool until
    an approver has agreed to the call.
    """

    name: str
    description: str
    parameters: dict[str, Any]
    fn: Callable[..., Any]
    requires_approval: bool = False
    hints: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not _NAME_PATTERN.match(self.name):
            raise ValueError(
                f"Invalid tool name {self.name!r}: use 1-64 letters, digits, '_' or '-'"
            )

    def to_schema(self) -> dict[str, Any]:
        """Return the tool definition in the Messages API tool format."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.parameters,
        }

    def invoke(self, arguments: Mapping[str, Any]) -> str:
        """Validate and convert ``arguments``, call the function, return its result as text.

        This runs the tool directly; ``requires_approval`` is enforced by
        :meth:`ToolRegistry.execute`.
        """
        self.check(arguments)
        converted = {
            name: convert(value, self.hints.get(name, Any), f"arguments.{name}")
            for name, value in arguments.items()
        }
        return _to_text(self.fn(**converted))

    def check(self, arguments: Mapping[str, Any]) -> None:
        """Raise :class:`ToolError` if ``arguments`` do not fit the schema. Runs no tool code."""
        if not isinstance(arguments, Mapping):
            raise ToolError("arguments must be a JSON object")
        validate(dict(arguments), self.parameters)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Call the wrapped function directly, bypassing validation."""
        return self.fn(*args, **kwargs)


@overload
def tool(fn: Callable[..., Any], /) -> Tool: ...
@overload
def tool(
    *,
    name: str | None = None,
    description: str | None = None,
    requires_approval: bool = False,
) -> Callable[[Callable[..., Any]], Tool]: ...


def tool(
    fn: Callable[..., Any] | None = None,
    /,
    *,
    name: str | None = None,
    description: str | None = None,
    requires_approval: bool = False,
) -> Tool | Callable[[Callable[..., Any]], Tool]:
    """Turn a function into a :class:`Tool`.

    Use it bare (``@tool``) or with overrides (``@tool(name="search")``). The
    tool's name defaults to the function name, its description to the docstring
    text before the first section heading such as ``Args:``, and its parameter
    schema is derived from the
    type hints. ``@tool(requires_approval=True)`` makes every call wait for the
    agent's approver.
    """

    def wrap(func: Callable[..., Any]) -> Tool:
        if inspect.iscoroutinefunction(func):
            raise TypeError(f"Tool {func.__name__!r} is async; the agent loop is synchronous")
        summary, _ = _parse_docstring(func.__doc__)
        return Tool(
            name=name or func.__name__,
            description=description or summary or func.__name__,
            parameters=build_parameters_schema(func),
            fn=func,
            requires_approval=requires_approval,
            hints=_hints(func),
        )

    return wrap(fn) if fn is not None else wrap


class ToolRegistry:
    """The set of tools an agent is allowed to call.

    Args:
        tools: Tools to register up front.
        max_output_chars: Longer tool outputs are cut to this length so a
            single call cannot flood the conversation. A short notice saying
            how much was left out is added after the cut.

    Raises:
        ValueError: if ``max_output_chars`` is negative.
    """

    def __init__(
        self, tools: Sequence[Tool] = (), *, max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS
    ) -> None:
        if max_output_chars < 0:
            raise ValueError("max_output_chars must not be negative")
        self._tools: dict[str, Tool] = {}
        self.max_output_chars = max_output_chars
        for item in tools:
            self.register(item)

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def register(self, item: Tool) -> Tool:
        """Add a tool. Names must be unique."""
        if not isinstance(item, Tool):
            raise TypeError("register() expects a Tool; decorate the function with @tool first")
        if item.name in self._tools:
            raise ValueError(f"A tool named {item.name!r} is already registered")
        self._tools[item.name] = item
        return item

    def get(self, name: str) -> Tool:
        """Return the tool called ``name`` or raise :class:`KeyError`."""
        return self._tools[name]

    def tools(self) -> tuple[Tool, ...]:
        """All registered tools, sorted by name for a stable order."""
        return tuple(self._tools[name] for name in sorted(self._tools))

    def schemas(self) -> list[dict[str, Any]]:
        """Tool definitions for every registered tool."""
        return [item.to_schema() for item in self.tools()]

    def require_approval(self, *names: str) -> None:
        """Mark already registered tools as needing approval.

        Raises:
            ValueError: for an unknown name, so a typo cannot leave a tool ungated.
        """
        for name in names:
            if name not in self._tools:
                available = ", ".join(sorted(self._tools)) or "(none)"
                raise ValueError(f"Unknown tool {name!r}. Available: {available}")
        for name in names:
            self._tools[name] = dataclasses.replace(self._tools[name], requires_approval=True)

    def review(self, call: ToolCall, approver: Approver | None) -> Decision | None:
        """Ask ``approver`` about ``call`` if its tool requires that.

        Returns ``None`` when there is nothing to decide: the tool is not gated,
        or the call is invalid and :meth:`execute` will reject it anyway.
        """
        item = self._tools.get(call.name)
        if item is None or not item.requires_approval:
            return None
        try:
            item.check(call.arguments)
        except ToolError:
            return None
        # The approver gets its own copy, so what it approves is what runs.
        return decide(dataclasses.replace(call, arguments=convert(call.arguments, Any)), approver)

    def needs_approval(self, call: ToolCall) -> bool:
        """True when ``call`` names a registered tool that requires approval."""
        item = self._tools.get(call.name)
        return item is not None and item.requires_approval

    def _capped(self, text: str) -> str:
        """Cut ``text`` to ``max_output_chars`` and say how much was left out."""
        if len(text) <= self.max_output_chars:
            return text
        omitted = len(text) - self.max_output_chars
        return f"{text[: self.max_output_chars]}\n... [truncated {omitted} characters]"

    def execute(self, call: ToolCall, decision: Decision | None = None) -> ToolResult:
        """Run one tool call. Never raises: failures become error results.

        A tool that requires approval only runs when ``decision`` approves it.
        Every result, including an error message, is cut to ``max_output_chars``.
        """
        token = _OUTPUT_LIMIT.set(self.max_output_chars)
        try:
            content, is_error = self._run(call, decision)
        finally:
            _OUTPUT_LIMIT.reset(token)
        return ToolResult(call.id, call.name, self._capped(content), is_error)

    def _run(self, call: ToolCall, decision: Decision | None) -> tuple[str, bool]:
        item = self._tools.get(call.name)
        if item is None:
            available = ", ".join(sorted(self._tools)) or "(none)"
            return f"Unknown tool {call.name!r}. Available: {available}", True
        try:
            if item.requires_approval and not (decision and decision.approved is True):
                item.check(call.arguments)
                reason = decision.reason if decision else "no approval was given"
                raise ToolError(
                    f"{call.name} did not run: approval denied" + (f" ({reason})" if reason else "")
                )
            return item.invoke(call.arguments), False
        except ToolError as exc:
            return str(exc) or f"{call.name} failed", True
        except failures() as exc:  # a bug in a tool must not crash the agent loop
            return f"{call.name} failed: {type(exc).__name__}: {exc}", True
