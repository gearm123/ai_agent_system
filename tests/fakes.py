"""Shared fakes for runner tests.

FakeGemini records every generate call and can also embed and extract.
Vectors are a deterministic bag of words, so semantic search is predictable.
"""

from __future__ import annotations

import json
import hashlib
import math
import re
from types import SimpleNamespace
from typing import Any


def bag_vector(text: str, width: int = 16) -> list[float]:
    values = [0.0] * width
    for token in re.findall(r"\w+", (text or "").lower()):
        bucket = hashlib.sha256(token.encode()).digest()[0] % width
        values[bucket] += 1.0
    if not any(values):
        values[0] = 1.0
    norm = math.sqrt(sum(value * value for value in values))
    return [value / norm for value in values]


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


class RateLimit(RuntimeError):
    status_code = 429


class ServerError(RuntimeError):
    status_code = 500


class FakeGemini:
    def __init__(self, responses: list[Any] | None = None, on_generate=None, extracts: list[Any] | None = None) -> None:
        self.responses = list(responses or [])
        self.extract_responses = list(extracts or [])
        self.calls: list[dict[str, Any]] = []
        self.expand_calls: list[str] = []
        self.embed_calls: list[dict[str, Any]] = []
        self.extract_calls: list[dict[str, Any]] = []
        self.on_generate = on_generate
        self.claim_results: list[list[str]] = []
        self.claim_calls: list[dict[str, str]] = []

    async def generate(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.on_generate is not None:
            await self.on_generate(self)
        if not self.responses:
            raise RuntimeError("Fake Gemini has no more responses.")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response

    async def expand_terms(self, query: str) -> Any:
        """A scripted chat response is not an expansion. Tests opt in by replacing this."""
        self.expand_calls.append(query)
        return SimpleNamespace(text="[]", candidates=[], usage_metadata=None)

    async def check_claims(self, draft: str, sources: str) -> Any:
        """The fact check of a dating message: clean unless a test scripts facts in claim_results."""
        self.claim_calls.append({"draft": draft, "sources": sources})
        facts = self.claim_results.pop(0) if self.claim_results else []
        return SimpleNamespace(text=json.dumps({"unsupported": facts}), candidates=[], usage_metadata=None)

    async def embed(self, text: str, task_type: str | None = None) -> list[float]:
        self.embed_calls.append({"text": text, "task_type": task_type})
        return bag_vector(text)

    async def structured_extract(self, **kwargs: Any) -> dict[str, Any]:
        self.extract_calls.append(kwargs)
        if not self.extract_responses:
            return {
                "summary": "",
                "doc_type": "unknown",
                "organizations": [],
                "people": [],
                "document_numbers": [],
                "issue_date": "",
                "due_date": "",
                "start_date": "",
                "end_date": "",
                "description": "",
            }
        response = self.extract_responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response
