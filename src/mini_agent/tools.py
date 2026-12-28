"""Tools: turning plain Python functions into things a model can call.

The :func:`tool` decorator inspects a function's type hints and docstring and
builds the JSON Schema a model needs in order to call it. :class:`ToolRegistry`
holds the tools an agent may use and executes calls safely, turning every
failure into an error result the model can read and react to.
"""

from __future__ import annotations

import inspect
import json
import re
import types
import typing
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Union, overload

from .types import ToolCall, ToolResult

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


# --- JSON Schema from type hints ---------------------------------------------


def schema_for(annotation: Any) -> dict[str, Any]:
    """Return the JSON Schema for one Python type annotation.

    Supported: ``str``, ``int``, ``float``, ``bool``, ``list[T]``,
    ``dict[str, T]``, ``Literal[...]``, ``Optional[T]`` / ``T | None``, other
    unions, and ``Annotated[T, "description"]``. ``Any`` or a missing
    annotation produces an unconstrained schema.

    Raises:
        TypeError: for annotations that have no JSON equivalent.
    """
    if annotation is inspect.Parameter.empty or annotation is Any:
        return {}
    if annotation is None or annotation is type(None):
        return {"type": "null"}
    if annotation in _PRIMITIVES:
        return {"type": _PRIMITIVES[annotation]}

    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)

    if origin is Annotated:
        schema = schema_for(args[0])
        description = next((meta for meta in args[1:] if isinstance(meta, str)), None)
        return {**schema, "description": description} if description else schema

    if origin is Literal:
        kinds = {_PRIMITIVES.get(type(value)) for value in args}
        if None in kinds:
            raise TypeError(f"Literal values must be str, int, float or bool: {annotation!r}")
        schema = {"enum": list(args)}
        if len(kinds) == 1:
            schema["type"] = kinds.pop()
        return schema

    if origin in (Union, types.UnionType):
        return {"anyOf": [schema_for(arg) for arg in args]}

    if annotation in (list, tuple) or origin in (list, tuple, Sequence):
        schema = {"type": "array"}
        if args and args[0] is not Ellipsis:
            schema["items"] = schema_for(args[0])
        return schema

    if annotation is dict or origin in (dict, Mapping):
        if args and args[0] is not str:
            raise TypeError(f"dict keys must be str to be valid JSON: {annotation!r}")
        schema = {"type": "object"}
        if len(args) == 2:
            schema["additionalProperties"] = schema_for(args[1])
        return schema

    raise TypeError(f"Cannot build a JSON schema for type {annotation!r}")


def _parse_docstring(doc: str | None) -> tuple[str, dict[str, str]]:
    """Split a docstring into its summary and Google-style ``Args:`` entries."""
    if not doc:
        return "", {}
    lines = inspect.cleandoc(doc).splitlines()
    summary_lines: list[str] = []
    for line in lines:
        if not line.strip():
            break
        summary_lines.append(line.strip())

    params: dict[str, str] = {}
    in_args = False
    current: str | None = None
    for line in lines:
        stripped = line.strip()
        if stripped in ("Args:", "Arguments:", "Parameters:"):
            in_args = True
            continue
        if not in_args:
            continue
        if stripped and not line.startswith((" ", "\t")):
            break  # a new, unindented section such as "Returns:"
        match = re.match(r"^(\w+)\s*(?:\([^)]*\))?:\s*(.*)$", stripped)
        if match:
            current = match.group(1)
            params[current] = match.group(2)
        elif current and stripped:
            params[current] += " " + stripped
    return " ".join(summary_lines), params


def build_parameters_schema(fn: Callable[..., Any]) -> dict[str, Any]:
    """Build the ``object`` schema describing ``fn``'s keyword arguments."""
    hints = typing.get_type_hints(fn, include_extras=True)
    _, doc_params = _parse_docstring(fn.__doc__)
    properties: dict[str, Any] = {}
    required: list[str] = []

    for name, param in inspect.signature(fn).parameters.items():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            raise TypeError(f"Tool {fn.__name__!r} cannot use *args or **kwargs")
        schema = dict(schema_for(hints.get(name, param.annotation)))
        if "description" not in schema and name in doc_params:
            schema["description"] = doc_params[name]
        if param.default is param.empty:
            required.append(name)
        elif param.default is not None:
            schema["default"] = param.default
        properties[name] = schema

    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


# --- argument validation -----------------------------------------------------


def validate(value: Any, schema: Mapping[str, Any], path: str = "arguments") -> None:
    """Check ``value`` against the subset of JSON Schema that :func:`schema_for` emits.

    Raises:
        ToolError: describing the first mismatch found.
    """
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            try:
                validate(value, option, path)
                return
            except ToolError:
                continue
        raise ToolError(f"{path}: {value!r} does not match any allowed type")

    expected = schema.get("type")
    if expected:
        allowed = _JSON_TYPES[expected]
        # bool is a subclass of int in Python but not in JSON.
        is_bool_mismatch = isinstance(value, bool) and expected in ("integer", "number")
        if not isinstance(value, allowed) or is_bool_mismatch:
            raise ToolError(f"{path}: expected {expected}, got {type(value).__name__}")

    if "enum" in schema and value not in schema["enum"]:
        raise ToolError(f"{path}: must be one of {schema['enum']}, got {value!r}")

    if expected == "array" and "items" in schema:
        for index, item in enumerate(value):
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


# --- Tool and registry -------------------------------------------------------


@dataclass(frozen=True)
class Tool:
    """A callable plus the metadata a model needs to use it."""

    name: str
    description: str
    parameters: dict[str, Any]
    fn: Callable[..., Any]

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
        """Validate ``arguments``, call the function and return its result as text."""
        if not isinstance(arguments, Mapping):
            raise ToolError("arguments must be a JSON object")
        validate(dict(arguments), self.parameters)
        result = self.fn(**arguments)
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False, default=str)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Call the wrapped function directly, bypassing validation."""
        return self.fn(*args, **kwargs)


@overload
def tool(fn: Callable[..., Any], /) -> Tool: ...
@overload
def tool(
    *, name: str | None = None, description: str | None = None
) -> Callable[[Callable[..., Any]], Tool]: ...


def tool(
    fn: Callable[..., Any] | None = None,
    /,
    *,
    name: str | None = None,
    description: str | None = None,
) -> Tool | Callable[[Callable[..., Any]], Tool]:
    """Turn a function into a :class:`Tool`.

    Use it bare (``@tool``) or with overrides (``@tool(name="search")``). The
    tool's name defaults to the function name, its description to the first
    paragraph of the docstring, and its parameter schema is derived from the
    type hints.
    """

    def wrap(func: Callable[..., Any]) -> Tool:
        summary, _ = _parse_docstring(func.__doc__)
        return Tool(
            name=name or func.__name__,
            description=description or summary or func.__name__,
            parameters=build_parameters_schema(func),
            fn=func,
        )

    return wrap(fn) if fn is not None else wrap


class ToolRegistry:
    """The set of tools an agent is allowed to call.

    Args:
        tools: Tools to register up front.
        max_output_chars: Longer tool outputs are cut to this length so a
            single call cannot flood the conversation.
    """

    def __init__(self, tools: Sequence[Tool] = (), *, max_output_chars: int = 4000) -> None:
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

    def execute(self, call: ToolCall) -> ToolResult:
        """Run one tool call. Never raises: failures become error results."""
        item = self._tools.get(call.name)
        if item is None:
            available = ", ".join(sorted(self._tools)) or "(none)"
            return ToolResult(
                call.id, call.name, f"Unknown tool {call.name!r}. Available: {available}", True
            )
        try:
            output = item.invoke(call.arguments)
        except ToolError as exc:
            return ToolResult(call.id, call.name, str(exc), True)
        except Exception as exc:  # a bug in a tool must not crash the agent loop
            return ToolResult(
                call.id, call.name, f"{call.name} failed: {type(exc).__name__}: {exc}", True
            )

        if len(output) > self.max_output_chars:
            omitted = len(output) - self.max_output_chars
            output = f"{output[: self.max_output_chars]}\n... [truncated {omitted} characters]"
        return ToolResult(call.id, call.name, output, False)
