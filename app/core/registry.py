"""Tool registry. An agent can call only the names in its own list."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.core.write_policy import CONFIRM_PARAMETERS

ToolFn = Callable[..., Awaitable[dict[str, Any]]]


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    implementation: ToolFn
    side_effect: bool = False
    timeout: float | None = None

    def effects(self, args: dict[str, Any]) -> bool:
        if self.name == "company_api_request":
            method = str(args.get("method") or "GET").upper()
            return method != "GET"
        return self.side_effect


class Registry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Tool '{spec.name}' is already registered.")
        if spec.side_effect or spec.name == "company_api_request":
            properties = {**(spec.parameters.get("properties") or {}), **CONFIRM_PARAMETERS}
            spec.parameters = {**spec.parameters, "properties": properties}
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def declarations(self, names: list[str]) -> list[ToolSpec]:
        specs: list[ToolSpec] = []
        for name in names:
            spec = self._tools.get(name)
            if spec is not None:
                specs.append(spec)
        return specs
