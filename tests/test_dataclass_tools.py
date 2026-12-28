"""Tests for dataclass and nested tool parameters."""

from __future__ import annotations

from dataclasses import InitVar, dataclass, field
from typing import Annotated, Any, Literal

import pytest

from mini_agent import ToolCall, ToolError, ToolRegistry, tool
from mini_agent.tools import schema_for


@dataclass(frozen=True)
class Item:
    """One order line.

    Attributes:
        sku: Product code.
        qty: How many.
    """

    sku: str
    qty: Annotated[int, "Units ordered"] = 1

    def __post_init__(self) -> None:
        if self.qty < 1:
            raise ValueError("qty must be positive")


@dataclass
class Order:
    items: list[Item]
    by_shelf: dict[str, Item] = field(default_factory=dict)
    gift: Item | None = None
    box: tuple[int, int] = (10, 20)
    speed: Literal["slow", "fast"] = "slow"


@dataclass
class Circle:
    radius: float


@dataclass
class Square:
    side: float


@dataclass
class Node:
    children: list[Node]


@dataclass
class NeedsInitVar:
    seed: InitVar[int]


@tool
def place(order: Order, note: str = "") -> str:
    """Place an order.

    Args:
        order: What to buy.
    """
    return repr(order)


ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "sku": {"type": "string", "description": "Product code."},
        "qty": {"type": "integer", "description": "Units ordered", "default": 1},
    },
    "required": ["sku"],
    "additionalProperties": False,
    "description": "One order line.",
}


def test_schema_describes_nested_dataclasses() -> None:
    assert place.parameters["properties"]["order"] == {
        "type": "object",
        "description": "What to buy.",
        "properties": {
            "items": {"type": "array", "items": ITEM_SCHEMA},
            "by_shelf": {"type": "object", "additionalProperties": ITEM_SCHEMA},
            "gift": {"anyOf": [ITEM_SCHEMA, {"type": "null"}]},
            "box": {
                "type": "array",
                "prefixItems": [{"type": "integer"}, {"type": "integer"}],
                "minItems": 2,
                "maxItems": 2,
                "default": [10, 20],
            },
            "speed": {"enum": ["slow", "fast"], "type": "string", "default": "slow"},
        },
        "required": ["items"],
        "additionalProperties": False,
    }


def test_arguments_arrive_as_dataclass_instances() -> None:
    received: list[Order] = []

    @tool
    def keep(order: Order) -> Order:
        """Keep an order."""
        received.append(order)
        return order

    text = keep.invoke(
        {
            "order": {
                "items": [{"sku": "A", "qty": 2}, {"sku": "B"}],
                "by_shelf": {"top": {"sku": "C"}},
                "gift": {"sku": "D"},
                "box": [1, 2],
            }
        }
    )
    assert received == [Order([Item("A", 2), Item("B", 1)], {"top": Item("C")}, Item("D"), (1, 2))]
    # A returned dataclass is reported as JSON, not as its repr.
    assert text.startswith('{"items": [{"sku": "A", "qty": 2}, {"sku": "B", "qty": 1}], ')


@pytest.mark.parametrize(
    ("order", "message"),
    [
        ({"items": [{"sku": "A", "qty": "2"}]}, "arguments.order.items[0].qty: expected integer, got str"),
        ({"items": [{"sku": "A", "qty": True}]}, "arguments.order.items[0].qty: expected integer, got bool"),
        ({"items": [{"sku": "A"}, {"qty": 1}]}, "arguments.order.items[1]: missing required argument 'sku'"),
        ({"items": [], "colour": 1}, "arguments.order: unexpected argument 'colour'"),
        ({"items": [], "by_shelf": {"top": {"sku": 1}}}, "arguments.order.by_shelf.top.sku: expected string, got int"),
        ({}, "arguments.order: missing required argument 'items'"),
        ("A", "arguments.order: expected object, got str"),
        # Raised by Item.__post_init__ while converting.
        ({"items": [{"sku": "A"}, {"sku": "B", "qty": 0}]}, "arguments.order.items[1]: qty must be positive"),
    ],
)  # fmt: skip
def test_errors_name_the_exact_location(order: Any, message: str) -> None:
    result = ToolRegistry([place]).execute(ToolCall("c1", "place", {"order": order}))
    assert (result.content, result.is_error) == (message, True)


def test_errors_inside_an_optional_dataclass_keep_their_path() -> None:
    with pytest.raises(ToolError) as caught:
        place.invoke({"order": {"items": [], "gift": {"sku": "A", "qty": "x"}}})
    assert "(arguments.order.gift.qty: expected integer, got str)" in str(caught.value)


def test_unions_pick_the_member_that_fits() -> None:
    @tool
    def area(shape: Circle | Square | None) -> str:
        """Name the shape."""
        return repr(shape)

    assert area.invoke({"shape": {"side": 2}}) == "Square(side=2)"
    assert area.invoke({"shape": {"radius": 1.5}}) == "Circle(radius=1.5)"
    assert area.invoke({"shape": None}) == "None"


def test_unsupported_dataclasses_fail_at_decoration_time() -> None:
    with pytest.raises(TypeError, match="Recursive dataclasses are not supported: Node"):
        schema_for(Node)
    with pytest.raises(TypeError, match="Cannot build a JSON schema"):
        schema_for(NeedsInitVar)


def test_a_dataclass_default_is_shown_as_json() -> None:
    @tool
    def ship(item: Item = Item("sample")) -> str:
        """Ship an item."""
        return item.sku

    assert ship.parameters["properties"]["item"]["default"] == {"sku": "sample", "qty": 1}
    assert ship.invoke({}) == "sample"
