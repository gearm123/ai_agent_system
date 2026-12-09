"""A company's Company API connections.

The first connection lives in CustomerConfig and keeps the tool name company_api_request. Every further one
is a CompanyApiConnection row with its own tool, api_<slug>_request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CompanyApiConnection
from app.security.crypto import decrypt_text

API_TOOL = "company_api_request"
PRIMARY = "primary"
PRIMARY_NAME = "Company API"
_EXTRA_TOOL = re.compile(r"api_[a-z0-9]+(?:_[a-z0-9]+)*_request")


@dataclass
class ApiConnection:
    id: str
    slug: str
    name: str
    base_url: str = ""
    auth: str = "bearer"
    token: str = ""
    guide: str = ""
    paths: list[str] = field(default_factory=list)
    write_paths: list[dict] = field(default_factory=list)
    catalogs: list[dict] = field(default_factory=list)
    template: str = ""
    kind: str = "rest"  # rest, or graphql: one endpoint, with allow-lists of root fields instead of paths
    query_fields: list[str] = field(default_factory=list)
    mutation_fields: list[str] = field(default_factory=list)
    row_limit: int = 200  # sql: most rows one query returns (its allowed tables are in query_fields, its URL is the token)

    @property
    def tool(self) -> str:
        return f"api_{self.slug}_request"


def is_api_tool(name: str) -> bool:
    return name == API_TOOL or bool(_EXTRA_TOOL.fullmatch(name or ""))


def find_connection(company: Any, tool: str) -> ApiConnection | None:
    """The additional connection behind this tool. None for the first one, and for a removed one."""
    return next((item for item in getattr(company, "company_api_connections", None) or [] if item.tool == tool), None)


def connection_settings(settings: Any, connection: ApiConnection) -> Any:
    """A settings copy whose company API fields are this connection's, so every API call works the same way."""
    bound = settings.model_copy(
        update={
            "company_api_mode": "live",
            "company_api_dataset": "",
            "company_api_base_url": connection.base_url,
            "company_api_token": connection.token,
            "company_api_auth": connection.auth or "bearer",
            "company_api_guide": connection.guide,
            "company_api_paths": list(connection.paths),
        }
    )
    bound._server = settings.server
    return bound


def slug_for(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:30].strip("_") or "connection"
    slug, number = base, 2
    while slug in taken:
        slug, number = f"{base}_{number}", number + 1
    return slug


async def load_connections(session: AsyncSession, settings: Any, customer_id: str) -> list[ApiConnection]:
    """The additional connections still in use, oldest first. Without settings the secrets are left out."""
    query = (
        select(CompanyApiConnection)
        .where(CompanyApiConnection.customer_id == customer_id, CompanyApiConnection.removed.is_(False))
        .order_by(CompanyApiConnection.created_at, CompanyApiConnection.slug)
    )
    return [
        ApiConnection(
            id=row.id,
            slug=row.slug,
            name=row.name,
            base_url=row.base_url,
            auth=row.auth or "bearer",
            token=decrypt_text(settings, row.token_enc) if settings is not None and row.token_enc else "",
            guide=row.guide,
            paths=[str(item) for item in row.paths or []],
            write_paths=list(row.write_paths or []),
            catalogs=list(row.catalogs or []),
            template=row.template,
            kind=row.kind or "rest",
            query_fields=[str(item) for item in row.query_fields or []],
            mutation_fields=[str(item) for item in row.mutation_fields or []],
            row_limit=row.row_limit or 200,
        )
        for row in (await session.execute(query)).scalars()
    ]
