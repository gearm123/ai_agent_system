"""Shared fakes for runner tests."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any


def text_response(text: str) -> SimpleNamespace:
    part = SimpleNamespace(text=text, function_call=None)
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))],
        usage_metadata=SimpleNamespace(prompt_token_count=5, candidates_token_count=3),
        text=text,
    )


def call_response(name: str, args: dict[str, Any], call_id: str = "call-1") -> SimpleNamespace:
    function_call = SimpleNamespace(name=name, args=args, id=call_id)
    part = SimpleNamespace(text=None, function_call=function_call)
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))],
        usage_metadata=SimpleNamespace(prompt_token_count=6, candidates_token_count=2),
        text=None,
    )


class FakeGemini:
    def __init__(self, responses: list[Any], on_generate=None) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.on_generate = on_generate

    async def generate(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.on_generate is not None:
            await self.on_generate(self)
        if not self.responses:
            raise RuntimeError("Fake Gemini has no more responses.")
        return self.responses.pop(0)
