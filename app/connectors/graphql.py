"""GraphQL Company API connections: reading an operation, the root-field allow-lists, and the HTTP call."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any

import httpx
from graphql import FieldNode, FragmentSpreadNode, GraphQLError, InlineFragmentNode, OperationDefinitionNode, OperationType, parse
from graphql.language.ast import FragmentDefinitionNode, SelectionSetNode

from app.connectors.api_connections import ApiConnection

KIND_REST = "rest"
KIND_GRAPHQL = "graphql"


class Refused(ValueError):
    """The operation must not run. The message goes back to the agent."""


@dataclass
class Operation:
    kind: str  # query or mutation
    fields: list[str]  # root fields, fragments included


def analyze(query: Any) -> Operation:
    """The operation type and every root field it selects. Raises Refused for anything that is not one query or mutation."""
    if not isinstance(query, str) or not query.strip():
        raise Refused("Give a GraphQL query.")
    try:
        document = parse(query)
    except GraphQLError as exc:
        raise Refused(f"The GraphQL operation could not be read: {exc.message}") from exc
    operations = [item for item in document.definitions if isinstance(item, OperationDefinitionNode)]
    fragments = {item.name.value: item for item in document.definitions if isinstance(item, FragmentDefinitionNode)}
    if len(operations) != 1:
        raise Refused("Send exactly one GraphQL operation.")
    operation = operations[0]
    if operation.operation == OperationType.SUBSCRIPTION:
        raise Refused("Subscriptions are not supported.")
    fields: list[str] = []

    def collect(selection_set: SelectionSetNode, seen: tuple[str, ...]) -> None:
        for selection in selection_set.selections:
            if isinstance(selection, FieldNode):
                if selection.name.value not in fields:
                    fields.append(selection.name.value)
            elif isinstance(selection, InlineFragmentNode):
                collect(selection.selection_set, seen)
            elif isinstance(selection, FragmentSpreadNode):
                name = selection.name.value
                if name not in fragments:
                    raise Refused(f"The fragment {name} is not defined.")
                if name not in seen:
                    collect(fragments[name].selection_set, (*seen, name))

    collect(operation.selection_set, ())
    return Operation("mutation" if operation.operation == OperationType.MUTATION else "query", fields)


def is_mutation(query: Any) -> bool:
    try:
        return analyze(query).kind == "mutation"
    except Refused:
        return False


def mutation_fields(query: Any) -> list[str]:
    try:
        operation = analyze(query)
    except Refused:
        return []
    return operation.fields if operation.kind == "mutation" else []


def check(connection: ApiConnection, query: Any) -> Operation:
    """The operation, if every root field is on the connection's allow-list. Otherwise Refused."""
    operation = analyze(query)
    allowed = set(connection.mutation_fields if operation.kind == "mutation" else connection.query_fields)
    denied = [name for name in operation.fields if name not in allowed]
    if denied:
        raise Refused(
            f"The {operation.kind} field(s) {', '.join(denied)} are not allowed on this API connection. "
            f"Allowed {operation.kind} fields: {', '.join(sorted(allowed)) or 'none'}."
        )
    return operation


def refusal_for(company: Any, tool: str, args: dict[str, Any]) -> str | None:
    """Why this GraphQL call must not even be queued for approval."""
    from app.connectors.api_connections import find_connection

    connection = find_connection(company, tool)
    if connection is None:
        return "This API connection was removed."
    try:
        check(connection, args.get("query"))
    except Refused as exc:
        return str(exc)
    return None


def _headers(settings: Any) -> tuple[dict[str, str], dict[str, str]]:
    headers: dict[str, str] = {"Content-Type": "application/json"}
    params: dict[str, str] = {}
    token = settings.company_api_token
    if token:
        style, _, name = (settings.company_api_auth or "bearer").strip().partition(":")
        style, name = style.strip().lower(), name.strip()
        if style == "header" and name:
            headers[name] = token
        elif style == "query" and name:
            params[name] = token
        elif style == "basic":
            headers["Authorization"] = "Basic " + base64.b64encode(token.encode("utf-8")).decode("ascii")
        elif style != "none":
            headers["Authorization"] = f"Bearer {token}"
    return headers, params


async def execute(settings: Any, query: str, variables: dict | None) -> dict:
    """POST the operation to the endpoint. A GraphQL error in the answer comes back as an error."""
    url = settings.company_api_base_url.strip()
    if not url:
        return {"error": "The GraphQL endpoint is not configured."}
    headers, params = _headers(settings)
    payload: dict[str, Any] = {"query": query}
    if variables:
        payload["variables"] = variables
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(url, params=params or None, json=payload, headers=headers)
    try:
        answer = response.json()
    except ValueError:
        answer = None
    errors = answer.get("errors") if isinstance(answer, dict) else None
    if errors:
        texts = [str(item.get("message") if isinstance(item, dict) else item) for item in errors if item]
        result: dict[str, Any] = {"error": "GraphQL error: " + "; ".join(texts)[:1000]}
        if isinstance(answer.get("data"), dict):
            result["data"] = answer["data"]
        return result
    if response.status_code >= 400:
        return {"error": f"Company API returned {response.status_code}", "body": response.text[:1000]}
    if not isinstance(answer, dict):
        return {"result": response.text[:4000]}
    return {"data": answer.get("data")}
