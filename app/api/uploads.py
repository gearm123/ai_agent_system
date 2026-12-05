"""Store a file for one company and add it to that company's uploads source."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UploadedItem, new_id, utcnow
from app.db.repositories import enable_customer_sources
from app.deps import get_session, identify, require_actor
from app.knowledge.index import DOCUMENT_TASK, replace_item_chunks, split_chunks
from app.knowledge.sanitize import clean_text
from app.knowledge.sync import _file_text
from app.llm.gemini_client import GeminiNotConfigured

router = APIRouter(prefix="/uploads", dependencies=[Depends(identify)])


@router.post("")
async def upload_file(
    request: Request,
    session: AsyncSession = Depends(get_session),
    file: UploadFile = File(...),
) -> dict:
    actor = require_actor(request.state.actor)
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The file is empty.")
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="The file is larger than 20 MB.")
    name = clean_text(file.filename or "") or "upload"
    text = clean_text(_file_text(name, file.content_type or "", data))
    item = UploadedItem(
        id=new_id(),
        customer_id=actor.customer_id,
        name=name,
        item_type=_suffix(name),
        author=actor.user_id,
        text=text,
        created_at=utcnow(),
    )
    session.add(item)
    await enable_customer_sources(session, actor.customer_id, ["uploads"])
    indexed = await index_upload(request.app.state.gemini, session, item)
    return {
        "item_id": item.id,
        "name": item.name,
        "customer_id": actor.customer_id,
        "characters": len(text),
        "indexed": indexed,
    }


async def index_upload(gemini, session: AsyncSession, item: UploadedItem) -> bool:
    if not item.text.strip():
        return False
    pieces = []
    try:
        for passage in split_chunks(item.text):
            vector = await gemini.embed(passage, task_type=DOCUMENT_TASK)
            pieces.append((passage, vector))
    except GeminiNotConfigured:
        return False
    except Exception:
        return False
    await replace_item_chunks(
        session,
        customer_id=item.customer_id,
        source="uploads",
        item_id=item.id,
        item_name=item.name,
        folder=None,
        owner_id=item.author,
        author=item.author,
        item_type=item.item_type,
        pieces=pieces,
    )
    return True


def _suffix(name: str) -> str:
    if "." not in name:
        return "file"
    return name.rsplit(".", 1)[-1].lower()[:20]
