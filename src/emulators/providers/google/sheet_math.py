"""Bounded numeric expressions for Sheets. Only the listed nodes have semantics."""

from __future__ import annotations

import ast
import math
import operator
import re
from typing import Any

_ADDRESS = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,5})")
_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: math.pow,
}


def _cell(name: str) -> tuple[int, int]:
    match = _ADDRESS.fullmatch(name)
    if not match:
        raise ValueError
    column = 0
    for letter in match[1]:
        column = column * 26 + ord(letter) - 64
    return int(match[2]) - 1, column - 1


class SheetValues:
    """Resolve references against one revision, sharing results only during that read."""

    def __init__(self, table: list[list[Any]]) -> None:
        self.table = table
        self.cache: dict[tuple[int, int], Any] = {}
        self.active: set[tuple[int, int]] = set()
        self.remaining = 100_000

    def read(self, r: int, c: int, *, formula: bool = False) -> Any:
        if r >= len(self.table) or c >= len(self.table[r]):
            return ""
        value = self.table[r][c]
        if not isinstance(value, dict) or "formulaValue" not in value:
            return value
        text = value["formulaValue"]
        if formula:
            return text
        key = (r, c)
        if key in self.active or len(self.active) >= 64:
            return "#REF!"
        if key not in self.cache:
            self.active.add(key)
            try:
                if len(text) > 2048 or not re.fullmatch(r"[A-Za-z0-9.$,(): +*/^%-]+", text[1:]):
                    raise ValueError
                expression = text[1:].strip().upper().replace("$", "").replace("^", "**")
                # Translate only a pair of A1 addresses into an internal range node.
                expression = re.sub(r"([A-Z]+[0-9]+):([A-Z]+[0-9]+)", r"RANGE(\1,\2)", expression)
                result = self._number(ast.parse(expression, mode="eval").body)
                if not math.isfinite(result):
                    raise OverflowError
                self.cache[key] = int(result) if result.is_integer() else result
            except ZeroDivisionError:
                self.cache[key] = "#DIV/0!"
            except OverflowError:
                self.cache[key] = "#NUM!"
            except (ValueError, RecursionError, SyntaxError) as exc:
                self.cache[key] = str(exc) if str(exc).startswith("#") else "#ERROR!"
            finally:
                self.active.remove(key)
        return self.cache[key]

    def _number(self, node: ast.expr) -> float:
        self.remaining -= 1
        if self.remaining < 0:
            raise ValueError
        if isinstance(node, ast.Constant) and type(node.value) in (float, int):
            return float(node.value)
        if isinstance(node, ast.Name):
            value = self.read(*_cell(node.id))
            if isinstance(value, str) and value.startswith("#"):
                raise ValueError(value)
            return float(value or 0)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            return self._number(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
        if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
            return _OPERATORS[type(node.op)](self._number(node.left), self._number(node.right))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            values = []
            for arg in node.args:
                if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == "RANGE":
                    if len(arg.args) != 2 or not all(isinstance(a, ast.Name) for a in arg.args):
                        raise ValueError
                    (r1, c1), (r2, c2) = (_cell(a.id) for a in arg.args if isinstance(a, ast.Name))
                    size = (r2 - r1 + 1) * (c2 - c1 + 1)
                    if r2 < r1 or c2 < c1 or size > self.remaining:
                        raise ValueError
                    self.remaining -= size
                    for r in range(r1, r2 + 1):
                        for c in range(c1, c2 + 1):
                            value = self.read(r, c)
                            if isinstance(value, str) and value.startswith("#"):
                                raise ValueError(value)
                            if type(value) in (int, float):
                                values.append(float(value))
                else:
                    values.append(self._number(arg))
            if node.func.id == "SUM":
                return math.fsum(values)
            if node.func.id == "AVERAGE":
                return math.fsum(values) / len(values)
            if node.func.id in ("MIN", "MAX"):
                return (min if node.func.id == "MIN" else max)(values, default=0.0)
            raise ValueError("#NAME?")
        raise ValueError


def rendered_table(table: list[list[Any]] | None) -> list[list[Any]] | None:
    if not table:
        return table
    values = SheetValues(table)
    return [[values.read(r, c) for c in range(len(row))] for r, row in enumerate(table)]
