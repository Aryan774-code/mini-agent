"""Tests for the @tool decorator, schema generation, validation and the registry."""

from __future__ import annotations

from typing import Annotated, Any, Literal, Optional

import pytest

from mini_agent.tools import Tool, ToolError, ToolRegistry, schema_for, tool, validate
from mini_agent.types import ToolCall


@tool
def book_table(
    name: str,
    guests: int,
    outdoor: bool = False,
    time: Annotated[str, "24-hour time such as 19:30"] = "19:00",
    tags: list[str] | None = None,
    area: Literal["bar", "garden", "main"] = "main",
) -> str:
    """Reserve a table.

    More detail that should not end up in the description.

    Args:
        name: Who the booking is for.
        guests: Number of people,
            including children.
    """
    return f"{name}:{guests}:{outdoor}:{time}:{tags}:{area}"


def test_decorator_builds_name_description_and_schema() -> None:
    assert isinstance(book_table, Tool)
    assert book_table.name == "book_table"
    assert book_table.description == "Reserve a table."
    assert book_table.parameters == {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Who the booking is for."},
            "guests": {
                "type": "integer",
                "description": "Number of people, including children.",
            },
            "outdoor": {"type": "boolean", "default": False},
            "time": {
                "type": "string",
                "description": "24-hour time such as 19:30",
                "default": "19:00",
            },
            "tags": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]},
            "area": {"enum": ["bar", "garden", "main"], "type": "string", "default": "main"},
        },
        "required": ["name", "guests"],
        "additionalProperties": False,
    }


def test_to_schema_uses_the_messages_api_tool_shape() -> None:
    schema = book_table.to_schema()
    assert set(schema) == {"name", "description", "input_schema"}
    assert schema["input_schema"] is book_table.parameters


def test_decorator_accepts_overrides_and_stays_callable() -> None:
    @tool(name="add", description="Add two numbers.")
    def add_numbers(a: float, b: float) -> float:
        return a + b

    assert (add_numbers.name, add_numbers.description) == ("add", "Add two numbers.")
    assert add_numbers(1, 2) == 3
    assert add_numbers.invoke({"a": 1, "b": 2.5}) == "3.5"


@pytest.mark.parametrize(
    ("annotation", "expected"),
    [
        (str, {"type": "string"}),
        (float, {"type": "number"}),
        (list[int], {"type": "array", "items": {"type": "integer"}}),
        (list, {"type": "array"}),
        (dict[str, float], {"type": "object", "additionalProperties": {"type": "number"}}),
        (Optional[int], {"anyOf": [{"type": "integer"}, {"type": "null"}]}),
        (int | str, {"anyOf": [{"type": "integer"}, {"type": "string"}]}),
        (Literal[1, 2], {"enum": [1, 2], "type": "integer"}),
        (Any, {}),
    ],
)
def test_schema_for_supported_annotations(annotation: Any, expected: dict[str, Any]) -> None:
    assert schema_for(annotation) == expected


def test_schema_for_rejects_types_without_a_json_form() -> None:
    with pytest.raises(TypeError):
        schema_for(bytes)
    with pytest.raises(TypeError):
        schema_for(dict[int, str])


def test_varargs_are_rejected_at_decoration_time() -> None:
    with pytest.raises(TypeError):

        @tool
        def bad(*items: str) -> str:
            return ""


def test_invalid_tool_names_are_rejected() -> None:
    with pytest.raises(ValueError):
        tool(name="has spaces")(lambda: "x")


@pytest.mark.parametrize(
    ("arguments", "fragment"),
    [
        ({"guests": 2}, "missing required argument 'name'"),
        ({"name": "Ada", "guests": "two"}, "arguments.guests: expected integer, got str"),
        ({"name": "Ada", "guests": True}, "expected integer, got bool"),
        ({"name": "Ada", "guests": 2, "vip": True}, "unexpected argument 'vip'"),
        ({"name": "Ada", "guests": 2, "area": "roof"}, "must be one of"),
        ({"name": "Ada", "guests": 2, "tags": ["a", 3]}, "does not match any allowed type"),
    ],
)
def test_invoke_validates_arguments(arguments: dict[str, Any], fragment: str) -> None:
    with pytest.raises(ToolError, match=fragment):
        book_table.invoke(arguments)


def test_invoke_passes_valid_arguments_through() -> None:
    result = book_table.invoke({"name": "Ada", "guests": 2, "tags": ["window"], "area": "bar"})
    assert result == "Ada:2:False:19:00:['window']:bar"


def test_validate_accepts_ints_where_numbers_are_expected() -> None:
    validate(3, {"type": "number"})
    with pytest.raises(ToolError):
        validate("3", {"type": "number"})


def test_non_string_results_are_json_encoded() -> None:
    @tool
    def stats() -> dict[str, int]:
        """Return counts."""
        return {"a": 1}

    assert stats.invoke({}) == '{"a": 1}'


# --- registry ---------------------------------------------------------------


def _registry() -> ToolRegistry:
    @tool
    def explode() -> str:
        """Always fails with a bug."""
        raise RuntimeError("kaboom")

    @tool
    def shout(text: str) -> str:
        """Upper-case some text."""
        return text.upper()

    return ToolRegistry([explode, shout])


def test_registry_lists_tools_sorted_and_rejects_duplicates() -> None:
    registry = _registry()
    assert [item.name for item in registry.tools()] == ["explode", "shout"]
    assert [schema["name"] for schema in registry.schemas()] == ["explode", "shout"]
    assert "shout" in registry and len(registry) == 2
    with pytest.raises(ValueError):
        registry.register(registry.get("shout"))
    with pytest.raises(TypeError):
        registry.register(lambda: None)  # type: ignore[arg-type]


def test_execute_returns_results_and_never_raises() -> None:
    registry = _registry()

    ok = registry.execute(ToolCall("c1", "shout", {"text": "hi"}))
    assert (ok.call_id, ok.content, ok.is_error) == ("c1", "HI", False)

    unknown = registry.execute(ToolCall("c2", "nope", {}))
    assert unknown.is_error and "Available: explode, shout" in unknown.content

    invalid = registry.execute(ToolCall("c3", "shout", {"text": 5}))
    assert invalid.is_error and "expected string" in invalid.content

    crashed = registry.execute(ToolCall("c4", "explode", {}))
    assert crashed.is_error and "RuntimeError: kaboom" in crashed.content


def test_execute_truncates_long_output() -> None:
    @tool
    def flood() -> str:
        """Return a lot of text."""
        return "x" * 500

    result = ToolRegistry([flood], max_output_chars=100).execute(ToolCall("c", "flood", {}))
    assert result.content.startswith("x" * 100 + "\n")
    assert result.content.endswith("[truncated 400 characters]")
