"""Company admins can open Approvals and decide any request, including their own."""

import pytest
from sqlalchemy import select

from app.core.approval_auth import authorize_approval
from app.db.models import Approval, ApprovalPolicy, Conversation, User
from app.deps import Actor
from app.staff.access import ensure_admin_approval_policies, sections_for


@pytest.mark.asyncio
@pytest.mark.parents("gil_test")
async def test_an_admin_sees_approvals_and_can_decide_their_own(session):
    session.add(Conversation(id="conversation-1", customer_id="gil_test", agent_name="email-triage"))
    await session.flush()
    session.add(User(id="gil", customer_id="gil_test", name="Gil", role="admin", allowed_agents=[]))
    session.add(User(id="sam", customer_id="gil_test", name="Sam", role="staff", allowed_agents=[]))
    approval = Approval(
        customer_id="gil_test",
        agent_name="email-triage",
        conversation_id="conversation-1",
        action="email_send",
        payload={"args": {"to": "gearm1234@gmail.com", "subject": "Note", "body": "Look at the tests."}, "_user_id": "gil"},
        summary="Send email to gearm1234@gmail.com",
    )
    session.add(approval)
    await session.commit()

    staff = await sections_for(session, await session.get(User, "sam"), "gil_test")
    assert "approvals" not in staff

    await ensure_admin_approval_policies(session)
    await session.commit()
    policies = (
        await session.execute(select(ApprovalPolicy).where(ApprovalPolicy.customer_id == "gil_test"))
    ).scalars().all()
    assert any(row.action == "*" and row.approver_role == "admin" for row in policies)

    admin = await sections_for(session, await session.get(User, "gil"), "gil_test")
    assert admin == ["chat", "approvals", "inbox", "reports", "admin"]
    await authorize_approval(session, Actor(customer_id="gil_test", user_id="gil"), approval)
