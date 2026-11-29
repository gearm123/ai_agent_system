"""Clock and a calculator that only evaluates arithmetic."""

from __future__ import annotations

import ast
from datetime import datetime
from zoneinfo import ZoneInfo

from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="get_current_datetime",
        description="The current date and time is already in your instructions. Call this only when another tool needs that value as an argument.",
        parameters={"type": "object", "properties": {}},
        implementation=get_current_datetime,
    ))
    registry.register(ToolSpec(
        name="calculate",
        description="Evaluate a safe arithmetic expression. Supports + - * / // % ** and parentheses. No names or function calls.",
        parameters={
            "type": "object",
            "properties": {"expression": {"type": "string", "description": "Arithmetic expression, for example (10000-9800)/10000."}},
            "required": ["expression"],
        },
        implementation=calculate,
    ))


async def get_current_datetime(ctx: ToolContext) -> dict:
    now = datetime.now(ZoneInfo(ctx.settings.timezone))
    return {"datetime": now.isoformat(), "timezone": ctx.settings.timezone, "date": now.date().isoformat()}


async def calculate(ctx: ToolContext, expression: str) -> dict:
    try:
        value = safe_calculate(expression)
    except ValueError as exc:
        return {"error": str(exc)}
    return {"expression": expression, "result": value}


def safe_calculate(expression: str) -> int | float:
    if len(expression) > 200:
        raise ValueError("Expression is too long.")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError("Expression is not valid arithmetic.") from exc
    return _eval(tree.body)


def _eval(node: ast.AST) -> int | float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _eval(node.operand)
        return value if isinstance(node.op, ast.UAdd) else -value
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow)):
        left = _eval(node.left)
        right = _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 8:
            raise ValueError("Exponent is too large.")
        try:
            return _apply(node.op, left, right)
        except ZeroDivisionError as exc:
            raise ValueError("Division by zero.") from exc
    raise ValueError("Only arithmetic operators are allowed.")


def _apply(op: ast.operator, left: int | float, right: int | float) -> int | float:
    if isinstance(op, ast.Add):
        return left + right
    if isinstance(op, ast.Sub):
        return left - right
    if isinstance(op, ast.Mult):
        return left * right
    if isinstance(op, ast.Div):
        return left / right
    if isinstance(op, ast.FloorDiv):
        return left // right
    if isinstance(op, ast.Mod):
        return left % right
    if isinstance(op, ast.Pow):
        return left ** right
    raise ValueError("Operator is not allowed.")
