"""Company data tools. Mock mode is the default so every agent can run without a client system."""

from __future__ import annotations

from dataclasses import replace

from app.companies import current_company, load_company
from app.connectors import get_company_api
from app.connectors.api_connections import ApiConnection, connection_settings, find_connection
from app.core.permissions import path_allowed, scoped_customer_id
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="get_order",
        description="Get one customer order by id, including status, date, total, and line items.",
        parameters={
            "type": "object",
            "properties": {"order_id": {"type": "string", "description": "Order id such as ORD-2401."}},
            "required": ["order_id"],
        },
        implementation=get_order,
    ))
    registry.register(ToolSpec(
        name="search_orders",
        description="Search orders by customer id, status, and date range. Dates are YYYY-MM-DD.",
        parameters={
            "type": "object",
            "properties": {
                "customer": {"type": "string", "description": "Customer id."},
                "status": {"type": "string", "description": "confirmed, shipped, delivered, or cancelled."},
                "date_from": {"type": "string", "description": "Inclusive start date."},
                "date_to": {"type": "string", "description": "Inclusive end date."},
            },
        },
        implementation=search_orders,
    ))
    registry.register(ToolSpec(
        name="get_customer",
        description="Find a customer by id or by part of the name.",
        parameters={
            "type": "object",
            "properties": {"customer_id_or_name": {"type": "string", "description": "Customer id or name."}},
            "required": ["customer_id_or_name"],
        },
        implementation=get_customer,
    ))
    registry.register(ToolSpec(
        name="search_customers",
        description="Search customers by name, id, or city.",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Search text."}},
            "required": ["query"],
        },
        implementation=search_customers,
    ))
    registry.register(ToolSpec(
        name="search_purchase_orders",
        description="Search purchase orders by supplier name and status.",
        parameters={
            "type": "object",
            "properties": {
                "supplier": {"type": "string", "description": "Part of the supplier name."},
                "status": {"type": "string", "description": "open, received, or cancelled."},
            },
        },
        implementation=search_purchase_orders,
    ))
    registry.register(ToolSpec(
        name="get_purchase_order",
        description="Get one purchase order by id, including items and total.",
        parameters={
            "type": "object",
            "properties": {"po_id": {"type": "string", "description": "Purchase order id such as PO-9001."}},
            "required": ["po_id"],
        },
        implementation=get_purchase_order,
    ))
    registry.register(ToolSpec(
        name="get_open_invoices",
        description="List unpaid customer invoices. Set overdue_only when the user asks about late payments.",
        parameters={
            "type": "object",
            "properties": {
                "customer": {"type": "string", "description": "Optional customer id."},
                "overdue_only": {"type": "boolean", "description": "When true, return only invoices past their due date."},
            },
        },
        implementation=get_open_invoices,
    ))
    registry.register(ToolSpec(
        name="get_business_summary",
        description="Summarize orders, overdue receivables, and open purchase orders. period is today, week, month, all, or YYYY-MM.",
        parameters={
            "type": "object",
            "properties": {"period": {"type": "string", "description": "today, week, month, all, or YYYY-MM."}},
            "required": ["period"],
        },
        implementation=get_business_summary,
    ))
    registry.register(ToolSpec(
        name="company_api_request",
        description="Call an allow-listed company API path. GET runs immediately. Any other method follows the company's write rules: it runs, waits for human approval, or is refused. The result says which.",
        parameters={
            "type": "object",
            "properties": {
                "method": {"type": "string", "description": "HTTP method."},
                "path": {"type": "string", "description": "Path beginning with /, for example /orders."},
                "params": {"type": "object", "description": "Query parameters."},
                "body": {"type": "object", "description": "JSON body for write methods."},
                "summary": {"type": "string", "description": "Short plain description of a change, for example 'Approve photographer tempo (ID 5)'."},
            },
            "required": ["method", "path"],
        },
        implementation=company_api_request,
    ))


async def get_order(ctx: ToolContext, order_id: str) -> dict:
    customer, error = scoped_customer_id(ctx, None)
    if error:
        return error
    row = await get_company_api(ctx.settings).get_order(order_id)
    if not row or (isinstance(row, dict) and row.get("error") and "id" not in row):
        return {"error": "Order not found"}
    if customer and str(row.get("customer_id")) != customer:
        return {"error": "Order not found"}
    return {"order": row}


async def search_orders(
    ctx: ToolContext,
    customer: str | None = None,
    status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict:
    forced, error = scoped_customer_id(ctx, customer)
    if error:
        return error
    rows = await get_company_api(ctx.settings).search_orders(
        customer=forced,
        status=status,
        date_from=date_from,
        date_to=date_to,
    )
    return {"orders": rows}


async def get_customer(ctx: ToolContext, customer_id_or_name: str) -> dict:
    forced, error = scoped_customer_id(ctx, None)
    if error:
        return error
    if forced:
        customer_id_or_name = forced
    row = await get_company_api(ctx.settings).get_customer(customer_id_or_name)
    if not row or (isinstance(row, dict) and row.get("error") and "id" not in row):
        return {"error": "Customer not found"}
    if forced and str(row.get("id")) != forced:
        return {"error": "Customer not found"}
    return {"customer": row}


async def search_customers(ctx: ToolContext, query: str) -> dict:
    if ctx.permissions.enforce_customer_scope:
        return await get_customer(ctx, query)
    rows = await get_company_api(ctx.settings).search_customers(query)
    return {"customers": rows}


async def search_purchase_orders(
    ctx: ToolContext,
    supplier: str | None = None,
    status: str | None = None,
) -> dict:
    rows = await get_company_api(ctx.settings).search_purchase_orders(supplier=supplier, status=status)
    return {"purchase_orders": rows}


async def get_purchase_order(ctx: ToolContext, po_id: str) -> dict:
    row = await get_company_api(ctx.settings).get_purchase_order(po_id)
    if not row or (isinstance(row, dict) and row.get("error") and "id" not in row):
        return {"error": "Purchase order not found"}
    return {"purchase_order": row}


async def get_open_invoices(
    ctx: ToolContext,
    customer: str | None = None,
    overdue_only: bool = False,
) -> dict:
    forced, error = scoped_customer_id(ctx, customer)
    if error:
        return error
    rows = await get_company_api(ctx.settings).get_open_invoices(customer=forced, overdue_only=overdue_only)
    return {"invoices": rows}


async def get_business_summary(ctx: ToolContext, period: str) -> dict:
    return await get_company_api(ctx.settings).get_business_summary(period)


async def company_api_request(
    ctx: ToolContext,
    method: str,
    path: str,
    params: dict | None = None,
    body: dict | None = None,
    summary: str | None = None,
) -> dict:
    if not path_allowed(ctx, path):
        return {"error": "This agent is not allowed to call that company API path."}
    return await get_company_api(ctx.settings).request(method, path, params=params, body=body)


_REQUEST_PARAMETERS = {
    "type": "object",
    "properties": {
        "method": {"type": "string", "description": "HTTP method."},
        "path": {"type": "string", "description": "Path beginning with /, for example /orders."},
        "params": {"type": "object", "description": "Query parameters."},
        "body": {"type": "object", "description": "JSON body for write methods."},
        "summary": {"type": "string", "description": "Short plain description of a change, for example 'Approve photographer tempo (ID 5)'."},
    },
    "required": ["method", "path"],
}


_GRAPHQL_PARAMETERS = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "One GraphQL query or mutation."},
        "variables": {"type": "object", "description": "Values for the operation's $variables."},
        "summary": {"type": "string", "description": "Short plain description of a mutation, for example 'Mark deal 5 as won'."},
    },
    "required": ["query"],
}


def _graphql_spec(connection: ApiConnection) -> ToolSpec:
    tool = connection.tool

    async def request(ctx: ToolContext, query: str, variables: dict | None = None, summary: str | None = None) -> dict:
        from app.connectors import graphql

        company = current_company.get()
        if company is None or company.customer_id != ctx.customer_id:
            company = await load_company(ctx.session, ctx.settings, ctx.customer_id)
        found = find_connection(company, tool)  # read again: it may have been edited or removed since
        if found is None:
            return {"error": "This API connection was removed."}
        try:
            graphql.check(found, query)
        except graphql.Refused as exc:
            return {"error": str(exc)}
        return await graphql.execute(connection_settings(ctx.settings, found), query, variables)

    return ToolSpec(
        name=tool,
        description=(
            f"Run a GraphQL query or mutation on the {connection.name} API. Only allow-listed root fields work; "
            "subscriptions are refused. A query runs immediately. A mutation follows the company's write rules: it "
            "waits for human approval or is refused, and it cannot be undone automatically. The result says which. "
            "GraphQL errors come back as an error."
        ),
        parameters=_GRAPHQL_PARAMETERS,
        implementation=request,
    )


_SQL_PARAMETERS = {
    "type": "object",
    "properties": {
        "sql": {"type": "string", "description": "One SELECT query over the allowed tables."},
        "summary": {"type": "string", "description": "Short plain description of what the query looks up."},
    },
    "required": ["sql"],
}


def _sql_spec(connection: ApiConnection) -> ToolSpec:
    tool = connection.tool

    async def request(ctx: ToolContext, sql: str, summary: str | None = None) -> dict:
        from app.connectors import sql_db

        company = current_company.get()
        if company is None or company.customer_id != ctx.customer_id:
            company = await load_company(ctx.session, ctx.settings, ctx.customer_id)
        found = find_connection(company, tool)  # read again: it may have been edited or removed since
        if found is None or found.kind != "sql":
            return {"error": "This API connection was removed."}
        return await sql_db.run(found, sql)

    return ToolSpec(
        name=tool,
        description=(
            f"Run one read-only SELECT query on the {connection.name} database. Only the allowed tables can be read, "
            "the result is limited to a number of rows, and nothing can be changed. Database errors come back as an error."
        ),
        parameters=_SQL_PARAMETERS,
        implementation=request,
    )


def connection_spec(connection: ApiConnection) -> ToolSpec:
    """The request tool of an additional API connection."""
    if connection.kind == "graphql":
        return _graphql_spec(connection)
    if connection.kind == "sql":
        return _sql_spec(connection)
    tool = connection.tool

    async def request(
        ctx: ToolContext,
        method: str,
        path: str,
        params: dict | None = None,
        body: dict | None = None,
        summary: str | None = None,
    ) -> dict:
        company = current_company.get()
        if company is None or company.customer_id != ctx.customer_id:
            company = await load_company(ctx.session, ctx.settings, ctx.customer_id)
        found = find_connection(company, tool)  # read again: it may have been edited or removed since
        if found is None:
            return {"error": "This API connection was removed."}
        bound = connection_settings(ctx.settings, found)
        return await company_api_request(replace(ctx, settings=bound), method, path, params=params, body=body)

    return ToolSpec(
        name=tool,
        description=(
            f"Call an allow-listed path of the {connection.name} API. GET runs immediately. Any other method follows "
            "the company's write rules: it runs, waits for human approval, or is refused. The result says which."
        ),
        parameters=_REQUEST_PARAMETERS,
        implementation=request,
    )
