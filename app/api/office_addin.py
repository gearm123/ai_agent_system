"""The Word and Excel task pane: its manifest, its pages, and its sign-in.

The pane runs inside Office, where the staff cookie may not be sent. Its sign-in dialog signs in as the staff
app does, then hands the pane a one-time code, which the pane exchanges for a staff session of its own and
sends in the X-Staff-Session header.
"""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import quoteattr

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies import current_company, load_company
from app.config import Settings
from app.core import client_actions
from app.core.approvals import enqueue_follow_up, publish_approval_event
from app.core.changes import ChangePlan, post_changes, record_change
from app.core.types import AgentPermissions, ToolContext
from app.db.models import Approval, ClientAction, User, utcnow
from app.deps import Actor, get_session, identify, require_actor
from app.security.client_ip import client_ip
from app.staff.access import PLATFORM_ROLE, user_email
from app.staff.login import issue_token, take_token
from app.staff.sessions import SESSION_HEADER, open_staff_session, revoke_token
from app.tools import excel_pane, word_pane
from app.widgets.limits import RateLimiter

router = APIRouter()
STATIC = Path(__file__).resolve().parents[2] / "static"
ICON_SIZES = (16, 32, 64, 80, 128)
CODE_MINUTES = 2
EXCHANGES_PER_IP = 30  # in a minute
BAD_CODE = "This sign-in code is not valid. Sign in again."

# The pages that frame a task pane in Office on the web. Desktop Office does not frame it.
OFFICE_FRAMES = (
    "https://*.officeapps.live.com",
    "https://*.office.com",
    "https://*.office365.com",
    "https://*.microsoft365.com",
    "https://*.cloud.microsoft",
    "https://*.sharepoint.com",
    "https://onedrive.live.com",
    "https://teams.microsoft.com",
)


class CodeIn(BaseModel):
    code: str = Field(min_length=8, max_length=200)


class ResultIn(BaseModel):
    result: dict


class StartIn(BaseModel):
    document: str = Field(default="", max_length=2000)


def frame_headers(request: Request, response: Response) -> None:
    """Only /addin pages may be framed by Office. Every other path keeps its own rules."""
    if request.url.path.startswith("/addin/"):
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self' " + " ".join(OFFICE_FRAMES)


def manifest_xml(settings: Settings) -> str:
    base = settings.public_base_url.strip().rstrip("/")
    addin_id = settings.office_addin_id.strip() or Settings.model_fields["office_addin_id"].default
    name = quoteattr((settings.app_name.strip() or "Staff App")[:125])
    description = quoteattr("Chat with your company's assistants inside Word and Excel.")

    def url(path: str) -> str:
        return quoteattr(base + path)

    def icons(tag: str, sizes: tuple[int, ...]) -> str:
        return "".join(f'<{tag} size="{size}" resid="Icon.{size}"/>' for size in sizes)

    def host(kind: str) -> str:
        return f"""
      <Host xsi:type="{kind}">
        <DesktopFormFactor>
          <GetStarted>
            <Title resid="Title"/>
            <Description resid="Description"/>
            <LearnMoreUrl resid="Taskpane.Url"/>
          </GetStarted>
          <ExtensionPoint xsi:type="PrimaryCommandSurface">
            <OfficeTab id="TabHome">
              <Group id="{kind}.Group">
                <Label resid="Title"/>
                <Icon>{icons("bt:Image", (16, 32, 80))}</Icon>
                <Control xsi:type="Button" id="{kind}.Open">
                  <Label resid="Open"/>
                  <Supertip><Title resid="Title"/><Description resid="Description"/></Supertip>
                  <Icon>{icons("bt:Image", (16, 32, 80))}</Icon>
                  <Action xsi:type="ShowTaskpane">
                    <TaskpaneId>Chat</TaskpaneId>
                    <SourceLocation resid="Taskpane.Url"/>
                  </Action>
                </Control>
              </Group>
            </OfficeTab>
          </ExtensionPoint>
        </DesktopFormFactor>
      </Host>"""

    images = "".join(f'\n        <bt:Image id="Icon.{size}" DefaultValue={url(f"/addin/icon-{size}.png")}/>' for size in (16, 32, 80))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<OfficeApp xmlns="http://schemas.microsoft.com/office/appforoffice/1.1"
    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
    xmlns:bt="http://schemas.microsoft.com/office/officeappbasictypes/1.0"
    xsi:type="TaskPaneApp">
  <Id>{addin_id}</Id>
  <Version>1.0.0.0</Version>
  <ProviderName>{name[1:-1]}</ProviderName>
  <DefaultLocale>en-US</DefaultLocale>
  <DisplayName DefaultValue={name}/>
  <Description DefaultValue={description}/>
  <IconUrl DefaultValue={url("/addin/icon-32.png")}/>
  <HighResolutionIconUrl DefaultValue={url("/addin/icon-64.png")}/>
  <SupportUrl DefaultValue={url("/app")}/>
  <AppDomains>
    <AppDomain>{base}</AppDomain>
    <AppDomain>https://accounts.google.com</AppDomain>
    <AppDomain>https://login.microsoftonline.com</AppDomain>
  </AppDomains>
  <Hosts>
    <Host Name="Document"/>
    <Host Name="Workbook"/>
  </Hosts>
  <DefaultSettings>
    <SourceLocation DefaultValue={url("/addin/taskpane")}/>
  </DefaultSettings>
  <Permissions>ReadWriteDocument</Permissions>
  <VersionOverrides xmlns="http://schemas.microsoft.com/office/taskpaneappversionoverrides" xsi:type="VersionOverridesV1_0">
    <Hosts>{host("Document")}{host("Workbook")}
    </Hosts>
    <Resources>
      <bt:Images>{images}
      </bt:Images>
      <bt:Urls>
        <bt:Url id="Taskpane.Url" DefaultValue={url("/addin/taskpane")}/>
      </bt:Urls>
      <bt:ShortStrings>
        <bt:String id="Title" DefaultValue={quoteattr((settings.app_name.strip() or "Staff App")[:32])}/>
        <bt:String id="Open" DefaultValue="Chat"/>
      </bt:ShortStrings>
      <bt:LongStrings>
        <bt:String id="Description" DefaultValue={description}/>
      </bt:LongStrings>
    </Resources>
  </VersionOverrides>
</OfficeApp>
"""


@router.get("/addin/manifest.xml", include_in_schema=False)
async def manifest(request: Request) -> Response:
    return Response(
        manifest_xml(request.app.state.settings),
        media_type="application/xml",
        headers={"Content-Disposition": 'attachment; filename="office-addin-manifest.xml"'},
    )


@router.get("/addin/icon-{size}.png", include_in_schema=False)
async def icon(size: int) -> FileResponse:
    if size not in ICON_SIZES:
        raise HTTPException(status_code=404, detail="Not found.")
    return FileResponse(STATIC / "addin" / f"icon-{size}.png")


@router.get("/addin/taskpane", include_in_schema=False)
@router.get("/addin/login", include_in_schema=False)
async def page() -> Response:
    built = STATIC / "app" / "addin.html"
    if not built.is_file():
        return HTMLResponse("<p>The staff app has not been built.</p>", status_code=503)
    return FileResponse(built, headers={"Cache-Control": "no-cache"})


@router.post("/addin/code")
async def issue_code(
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(identify),
) -> dict:
    """Called by the sign-in dialog, with the cookie it just got (so the CSRF check applies)."""
    require_actor(actor)
    staff = request.state.staff_session
    if staff is None or staff.embedded or request.headers.get(SESSION_HEADER) is not None:
        raise HTTPException(status_code=403, detail="Sign in again.")
    user = await session.get(User, actor.user_id)
    code = await issue_token(
        session,
        purpose="addin",
        email=user_email(user),
        minutes=CODE_MINUTES,
        user_id=user.id,
        customer_id=actor.customer_id or None,
    )
    return {"code": code}


@router.post("/addin/session")
async def exchange_code(body: CodeIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    limiter = getattr(request.app.state, "addin_limiter", None)
    if limiter is None:
        limiter = request.app.state.addin_limiter = RateLimiter()
    if not limiter.allow("addin-code:" + client_ip(request), EXCHANGES_PER_IP, 60):
        raise HTTPException(status_code=429, detail="Too many attempts, try again in a few minutes.")
    row = await take_token(session, body.code.strip(), "addin")
    user = await session.get(User, row.user_id) if row is not None else None
    if user is None or not user.active:
        raise HTTPException(status_code=401, detail=BAD_CODE)
    raw = await open_staff_session(
        session,
        user_id=user.id,
        customer_id=row.customer_id,
        platform_admin=user.role == PLATFORM_ROLE,
    )
    return {"session_token": raw}


@router.post("/addin/sign-out")
async def sign_out(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await revoke_token(session, request.headers.get(SESSION_HEADER))
    return {"status": "signed_out"}


def _pane(request: Request):
    staff = client_actions.pane_session(request)
    if staff is None:
        raise HTTPException(status_code=403, detail="Use the task pane.")
    return staff


@router.post("/addin/actions/{action_id}/result")
async def action_result(
    action_id: str,
    body: ResultIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(identify),
) -> dict:
    """What the pane did. A waiting run picks it up; an approved edit is finished here."""
    row, result = await client_actions.answer(session, action_id, _pane(request).id, body.result)
    if row.approval_id:
        await _finish_approved(session, request, row, result)
    return {"status": "received"}


@router.post("/addin/approvals/{approval_id}/start")
async def start_approved(
    approval_id: str,
    body: StartIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: Actor = Depends(identify),
) -> dict:
    """Hand an approved edit to the pane of the person who asked for it, once."""
    staff = _pane(request)
    approval = await session.get(Approval, approval_id)
    if (
        approval is None
        or approval.customer_id != actor.customer_id
        or approval.action not in client_actions.PANE_EDIT_TOOLS
        or (approval.payload or {}).get("_user_id") != actor.user_id
    ):
        raise HTTPException(status_code=404, detail="Approval not found.")
    args = dict((approval.payload or {}).get("args") or {})
    if args.get("_document", "") != body.document[:500]:
        raise HTTPException(status_code=409, detail="Open the document this edit was asked for.")
    claimed = await session.execute(
        update(Approval).where(Approval.id == approval_id, Approval.status == "approved").values(status="applying")
    )
    if claimed.rowcount != 1:
        raise HTTPException(status_code=409, detail="This edit was already applied.")
    send = {key: value for key, value in args.items() if not key.startswith("_")}
    send["_expect"] = args.get("_expect", "")
    if approval.action in ("word_insert", "word_replace"):
        send["track_changes"] = True
    row = ClientAction(
        run_id=approval.run_id, conversation_id=approval.conversation_id, session_id=staff.id,
        approval_id=approval.id, tool=approval.action, args=send,
    )
    session.add(row)
    await session.commit()
    return {"id": row.id, "tool": row.tool, "args": send}


async def _finish_approved(session: AsyncSession, request: Request, row: ClientAction, result: dict) -> None:
    approval = await session.get(Approval, row.approval_id)
    await session.refresh(approval)
    failed = "error" in result
    args = (approval.payload or {}).get("args") or {}
    excel = approval.action == "excel_write"
    if excel:
        result = excel_pane.completed(args, result, str(args.get("_document") or ""))
    approval.status = "failed" if failed else "executed"
    approval.result = excel_pane.for_model(result) if excel else result
    approval.decided_at = approval.decided_at or utcnow()
    row.args = {}
    await session.commit()
    company = await load_company(session, request.app.state.settings, approval.customer_id)
    token = current_company.set(company)
    try:
        if not failed:
            ctx = ToolContext(
                agent_name=approval.agent_name, customer_id=approval.customer_id, user_id=None,
                conversation_id=approval.conversation_id, run_id=approval.run_id or "",
                settings=request.app.state.settings, session=session, permissions=AgentPermissions(),
                context={}, delegation_depth=0, gemini=None, registry=None, agents={},
            )
            done = result if excel else {**result, "note": word_pane.REVIEW_NOTE}
            change = await record_change(ctx, approval.action, args, done, ChangePlan())
            if change:
                await post_changes(session, run_id=approval.run_id or "", conversation_id=approval.conversation_id, only=[change])
        note = "" if excel else word_pane.REVIEW_NOTE
        text = f"{approval.summary} Status: {approval.status}. {result.get('error') or note}".rstrip()
        await publish_approval_event(
            session, approval, text=text, template="approval_finished",
            data={"summary": approval.summary, "status": approval.status},
        )
        await enqueue_follow_up(session, approval)
        await session.commit()
    finally:
        current_company.reset(token)
