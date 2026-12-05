"""Chunks embedded ahead of time, then compared with a question.

Postgres stores a pgvector column and searches with it. SQLite keeps the same
vectors as JSON and scores them in Python, which is what the tests use.
"""

from __future__ import annotations

import math

from sqlalchemy import bindparam, delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import KnowledgeChunk
from app.knowledge.sanitize import clean, clean_text

DOCUMENT_TASK = "RETRIEVAL_DOCUMENT"
QUERY_TASK = "RETRIEVAL_QUERY"
CHUNK_SIZE = 2000
CHUNK_OVERLAP = 200


def normalize(values: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in values))
    if norm == 0:
        return list(values)
    return [value / norm for value in values]


def split_chunks(body: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    text_value = (body or "").strip()
    if not text_value:
        return []
    if len(text_value) <= size:
        return [text_value]
    pieces: list[str] = []
    start = 0
    while start < len(text_value):
        pieces.append(text_value[start : start + size])
        if start + size >= len(text_value):
            break
        start += size - overlap
    return pieces


def cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot / (left_norm * right_norm)


async def replace_item_chunks(
    session: AsyncSession,
    *,
    customer_id: str,
    source: str,
    item_id: str,
    item_name: str,
    folder: str | None,
    owner_id: str | None,
    pieces: list[tuple[str, list[float]]],
    item_date: str | None = None,
    item_type: str | None = None,
    author: str | None = None,
) -> int:
    item_id, item_name, folder, owner_id, item_date, item_type, author = clean(
        [item_id, item_name, folder, owner_id, item_date, item_type, author]
    )
    await session.execute(
        delete(KnowledgeChunk).where(
            KnowledgeChunk.customer_id == customer_id,
            KnowledgeChunk.source == source,
            KnowledgeChunk.item_id == item_id,
        )
    )
    rows: list[KnowledgeChunk] = []
    for index, (passage, embedding) in enumerate(pieces):
        row = KnowledgeChunk(
            customer_id=customer_id,
            source=source,
            item_id=item_id,
            item_name=item_name,
            folder=folder,
            owner_id=owner_id,
            item_date=item_date,
            item_type=item_type,
            author=author,
            chunk_index=index,
            text=clean_text(passage),
            embedding=embedding,
        )
        session.add(row)
        rows.append(row)
    await session.flush()
    if rows and _postgres(session):
        for row in rows:
            literal = "[" + ",".join(f"{value:.8f}" for value in row.embedding) + "]"
            await session.execute(
                text("UPDATE knowledge_chunks SET embedding_vec = CAST(:vector AS vector) WHERE id = :id"),
                {"vector": literal, "id": row.id},
            )
    await session.commit()
    return len(rows)


async def search_chunks(
    session: AsyncSession,
    *,
    customer_id: str,
    sources: list[str],
    query_embedding: list[float],
    limit: int,
    folders: list[str] | None = None,
) -> list[dict]:
    """folders, when given, limits the search to chunks stored under those folders."""
    if not sources or folders == []:
        return []
    if _postgres(session):
        try:
            return await _search_postgres(
                session,
                customer_id=customer_id,
                sources=sources,
                query_embedding=query_embedding,
                limit=limit,
                folders=folders,
            )
        except Exception:
            await session.rollback()
    return await _search_python(
        session,
        customer_id=customer_id,
        sources=sources,
        query_embedding=query_embedding,
        limit=limit,
        folders=folders,
    )


async def _search_python(
    session: AsyncSession,
    *,
    customer_id: str,
    sources: list[str],
    query_embedding: list[float],
    limit: int,
    folders: list[str] | None = None,
) -> list[dict]:
    query = select(KnowledgeChunk).where(
        KnowledgeChunk.customer_id == customer_id,
        KnowledgeChunk.source.in_(sources),
    )
    if folders is not None:
        query = query.where(KnowledgeChunk.folder.in_(folders))
    result = await session.execute(query)
    ranked = [_row_dict(row, cosine(query_embedding, list(row.embedding or []))) for row in result.scalars().all()]
    ranked.sort(key=lambda item: item["score"], reverse=True)
    return ranked[:limit]


async def _search_postgres(
    session: AsyncSession,
    *,
    customer_id: str,
    sources: list[str],
    query_embedding: list[float],
    limit: int,
    folders: list[str] | None = None,
) -> list[dict]:
    only = "" if folders is None else "AND folder IN :folders"
    expanding = ["sources"] if folders is None else ["sources", "folders"]
    literal = "[" + ",".join(f"{value:.8f}" for value in query_embedding) + "]"
    statement = text(
        f"""
        SELECT source, item_id, item_name, folder, owner_id, item_date, item_type, author, text,
               1 - (embedding_vec <=> CAST(:query AS vector)) AS score
        FROM knowledge_chunks
        WHERE customer_id = :customer_id
          AND source IN :sources
          AND embedding_vec IS NOT NULL
          {only}
        ORDER BY embedding_vec <=> CAST(:query AS vector)
        LIMIT :limit
        """
    ).bindparams(*(bindparam(name, expanding=True) for name in expanding))
    result = await session.execute(
        statement,
        {
            "query": literal,
            "customer_id": customer_id,
            "sources": list(sources),
            "limit": limit,
            **({} if folders is None else {"folders": list(folders)}),
        },
    )
    return [
        {
            "source": row.source,
            "item_id": row.item_id,
            "name": row.item_name,
            "folder": row.folder,
            "owner_id": row.owner_id,
            "item_date": row.item_date,
            "item_type": row.item_type,
            "author": row.author,
            "passage": row.text,
            "score": round(float(row.score), 4),
        }
        for row in result
    ]


def _row_dict(row: KnowledgeChunk, score: float) -> dict:
    return {
        "source": row.source,
        "item_id": row.item_id,
        "name": row.item_name,
        "folder": row.folder,
        "owner_id": row.owner_id,
        "item_date": row.item_date,
        "item_type": row.item_type,
        "author": row.author,
        "passage": row.text,
        "score": round(score, 4),
    }


def _postgres(session: AsyncSession) -> bool:
    bind = session.bind
    return bind is not None and bind.dialect.name == "postgresql"
