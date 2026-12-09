"""Client tools: tools of a run that the Office task pane carries out, not the server.

The run stores an action and waits. The pane sees it while polling the chat, does it with Office.js and posts
the result. Only the pane session that started the run may answer, once. No answer in time is a tool error.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, Approval, ClientAction
from app.staff.sessions import SESSION_HEADER

WAIT_SECONDS = 60.0
POLL_SECONDS = 0.25
MAX_RESULT_CHARS = 60_000
# An Excel write also returns what the cells held before it, which must reach the change record.
MAX_CELLS_CHARS = 400_000

# The client tools that change the document.
PANE_EDIT_TOOLS = {"word_insert", "word_replace", "word_comment", "excel_write"}

NO_ANSWER = (
    "The task pane did not answer. It may be closed or showing another document. Do not assume anything was "
    "done; ask the user to open the pane in this document and try again."
)
TOO_LARGE = "The result from the document was too large. Read a smaller part."


@dataclass
class Pane:
    """The task pane a run came from."""

    session_id: str
    host: str
    tracking: bool = False  # the host can switch Track Changes on (WordApi 1.4)
    comments: bool = False
    document: str = ""  # tells documents apart, so an approved edit is not applied to another one


def pane_session(request: Request) -> Any:
    """The signed-in session of a task pane: sent in the header, and not the website embed's."""
    staff = getattr(request.state, "staff_session", None)
    if staff is None or staff.embedded or request.headers.get(SESSION_HEADER) is None:
        return None
    return staff


def pane_from(request: Request, client: dict | None) -> Pane | None:
    staff = pane_session(request)
    if staff is None or not isinstance(client, dict) or not client.get("host"):
        return None
    return Pane(
        session_id=staff.id,
        host=str(client.get("host"))[:20],
        tracking=client.get("tracking") is True,
        comments=client.get("comments") is True,
        document=str(client.get("document") or "")[:500],
    )


async def ask(ctx: Any, tool: str, args: dict[str, Any], wait: float | None = None) -> dict[str, Any]:
    """Have the pane do one thing, and wait for its answer."""
    session: AsyncSession = ctx.session
    row = ClientAction(
        run_id=ctx.run_id or None, conversation_id=ctx.conversation_id, session_id=ctx.pane.session_id, tool=tool, args=args
    )
    session.add(row)
    await session.commit()
    deadline = time.monotonic() + (WAIT_SECONDS if wait is None else min(wait, WAIT_SECONDS))
    while True:
        await asyncio.sleep(POLL_SECONDS)
        found = (await session.execute(select(ClientAction.status, ClientAction.result).where(ClientAction.id == row.id))).one()
        stopped = await session.scalar(select(AgentRun.stop_requested).where(AgentRun.id == ctx.run_id))
        await session.commit()  # a new transaction next time, so another request's answer is seen
        if found.status == "answered":
            result = found.result or {}
            break
        if stopped or time.monotonic() >= deadline:
            expired = await session.execute(
                update(ClientAction)
                .where(ClientAction.id == row.id, ClientAction.status == "pending")
                .values(status="expired", args={})
            )
            await session.commit()
            if expired.rowcount:  # otherwise it was answered just now
                return {"error": "The user stopped this run." if stopped else NO_ANSWER}
    await session.execute(update(ClientAction).where(ClientAction.id == row.id).values(args={}, result=None))
    await session.commit()
    return result


async def answer(session: AsyncSession, action_id: str, session_id: str, result: dict) -> tuple[ClientAction, dict]:
    """Take the pane's result. Another session, or a second answer, is refused."""
    row = await session.get(ClientAction, action_id)
    if row is None or row.session_id != session_id:
        raise HTTPException(status_code=404, detail="Not found.")
    limit = MAX_CELLS_CHARS if row.tool in ("excel_write", "excel_probe") else MAX_RESULT_CHARS
    if len(json.dumps(result, ensure_ascii=False, default=str)) > limit:
        result = {"error": TOO_LARGE}
    claimed = await session.execute(
        update(ClientAction)
        .where(ClientAction.id == action_id, ClientAction.status == "pending")
        .values(status="answered", result=result)
    )
    await session.commit()
    if claimed.rowcount != 1:
        raise HTTPException(status_code=409, detail="This action was already answered or has expired.")
    return row, result


async def for_pane(session: AsyncSession, request: Request, user_id: str, conversation_id: str) -> dict:
    """What the polling pane has to do in this chat. Empty for everyone else."""
    staff = pane_session(request)
    if staff is None:
        return {}
    actions = await session.scalars(
        select(ClientAction)
        .where(
            ClientAction.conversation_id == conversation_id,
            ClientAction.session_id == staff.id,
            ClientAction.status == "pending",
            ClientAction.approval_id.is_(None),
        )
        .order_by(ClientAction.created_at)
    )
    approved = await session.scalars(
        select(Approval).where(
            Approval.conversation_id == conversation_id,
            Approval.status == "approved",
            Approval.action.in_(PANE_EDIT_TOOLS),
        )
    )
    return {
        "client_actions": [{"id": row.id, "tool": row.tool, "args": row.args} for row in actions],
        "ready_edits": [row.id for row in approved if (row.payload or {}).get("_user_id") == user_id],
    }
