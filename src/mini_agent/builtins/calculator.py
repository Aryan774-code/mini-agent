"""A calculator that evaluates arithmetic without ``eval``.

The expression is parsed with :mod:`ast` and the resulting tree is walked by
hand. Only an explicit allow-list of node types, operators, names and
functions is accepted; everything else (attribute access, subscripts, calls to
anything not listed, comprehensions, lambdas, ...) is rejected before any of
it can run.
"""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Callable
from typing import Any

from ..tools import ToolError, tool

MAX_EXPRESSION_LENGTH = 200
MAX_EXPONENT = 1000
MAX_RESULT_BITS = 20_000

Number = int | float


def _round(value: Number, digits: int | None = None) -> Number:
    """``round`` with a limit: rounding an int to -N digits computes ``10 ** N``."""
    if digits is not None and abs(digits) > MAX_EXPONENT:
        raise ToolError(f"Too many digits to round to (limit {MAX_EXPONENT})")
    return round(value, digits)


_BINARY_OPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_CONSTANTS: dict[str, float] = {"pi": math.pi, "e": math.e, "tau": math.tau}
_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "abs": abs,
    "round": _round,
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


def _power(base: Number, exponent: Number) -> Number:
    """``base ** exponent`` with limits that keep the result a sane size."""
    if abs(exponent) > MAX_EXPONENT:
        raise ToolError(f"Exponent too large (limit {MAX_EXPONENT})")
    if isinstance(base, int) and isinstance(exponent, int) and exponent > 0:
        if base.bit_length() * exponent > MAX_RESULT_BITS:
            raise ToolError("Result would be too large")
    result = base**exponent
    if isinstance(result, complex):
        raise ToolError("Result is not a real number")
    return result


def _check_number(value: Any) -> Number:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolError("Only numbers are supported")
    if isinstance(value, int) and value.bit_length() > MAX_RESULT_BITS:
        raise ToolError("Result would be too large")
    if isinstance(value, float) and not math.isfinite(value):
        raise ToolError("Result is too large or undefined")
    return value


def _eval(node: ast.AST) -> Number:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant):
        return _check_number(node.value)
    if isinstance(node, ast.Name):
        if node.id in _CONSTANTS:
            return _CONSTANTS[node.id]
        raise ToolError(f"Unknown name {node.id!r}")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _check_number(_UNARY_OPS[type(node.op)](_eval(node.operand)))
    if isinstance(node, ast.BinOp):
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow):
            return _check_number(_power(left, right))
        if type(node.op) in _BINARY_OPS:
            return _check_number(_BINARY_OPS[type(node.op)](left, right))
        raise ToolError(f"Operator {type(node.op).__name__} is not allowed")
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCTIONS:
            raise ToolError("Only these functions are allowed: " + ", ".join(sorted(_FUNCTIONS)))
        if node.keywords:
            raise ToolError("Keyword arguments are not allowed")
        arguments = [_eval(argument) for argument in node.args]
        return _check_number(_FUNCTIONS[node.func.id](*arguments))
    raise ToolError(f"{type(node).__name__} is not allowed in expressions")


def evaluate(expression: str) -> Number:
    """Evaluate an arithmetic expression and return a number.

    Raises:
        ToolError: if the expression is malformed, uses anything outside the
            allow-list, or fails mathematically (for example division by zero).
    """
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise ToolError(f"Expression too long (limit {MAX_EXPRESSION_LENGTH} characters)")
    if not expression.strip():
        raise ToolError("Expression is empty")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ToolError(f"Not a valid expression: {expression!r}") from exc
    try:
        return _eval(tree)
    except ZeroDivisionError as exc:
        raise ToolError("Division by zero") from exc
    except (OverflowError, ValueError, TypeError, RecursionError) as exc:
        raise ToolError(f"Cannot compute that: {exc}") from exc


@tool
def calculator(expression: str) -> str:
    """Evaluate an arithmetic expression and return the result.

    Supports + - * / // % **, parentheses, the constants pi, e and tau, and the
    functions abs, round, min, max, sqrt, floor, ceil, log, log10, exp, sin, cos, tan.

    Args:
        expression: The expression to evaluate, for example "round(12 * 19.99, 2)".
    """
    result = evaluate(expression)
    try:
        return str(result)
    except ValueError as exc:  # Python limits how many digits it converts to text
        raise ToolError("Result has too many digits to display") from exc
