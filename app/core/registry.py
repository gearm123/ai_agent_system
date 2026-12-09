"""Tool registry. An agent can call only the names in its own list."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.connectors.api_connections import is_api_tool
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
    external: bool = False  # from a connected server, which checks the arguments itself
    confirm: bool = False  # set on registration: the runner takes needs_confirmation and reason for itself

    def effects(self, args: dict[str, Any]) -> bool:
        if is_api_tool(self.name):
            if "query" in args and "method" not in args:  # a GraphQL connection: only a mutation writes
                from app.connectors.graphql import is_mutation

                return is_mutation(args.get("query"))
            method = str(args.get("method") or "GET").upper()
            return method != "GET"
        return self.side_effect


def _with_confirmation(spec: ToolSpec) -> ToolSpec:
    if spec.side_effect or is_api_tool(spec.name):
        own = spec.parameters.get("properties") or {}
        if not (spec.external and set(own) & set(CONFIRM_PARAMETERS)):  # its own arguments of those names stay its own
            spec.parameters = {**spec.parameters, "properties": {**own, **CONFIRM_PARAMETERS}}
            spec.confirm = True
    return spec


class Registry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Tool '{spec.name}' is already registered.")
        self._tools[spec.name] = _with_confirmation(spec)

    def extended(self, specs: list[ToolSpec]) -> "Registry":
        """A copy for one run that also has these tools."""
        copy = Registry()
        copy._tools = {**self._tools, **{spec.name: _with_confirmation(spec) for spec in specs}}
        return copy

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
