"""The chat offers Approve and Reject only to users who may approve that item."""

from __future__ import annotations

import pytest

from app.db.models import ApprovalPolicy, User
from app.db.repositories import create_approval, save_customer, sync_agents
from app.staff.sessions import open_staff_session


async def _chat(api, *, role: str, requester: str = "someone-else", policy: str = "", action: str = "refund", embedded: bool = False):
    """A viewer's own chat holding one pending approval."""
    client, application = api
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=["office-assistant"], sources=[])
        session.add(User(id="viewer", customer_id="acme_test", name="Vee", role=role, allowed_agents=[]))
        if policy:
            session.add(ApprovalPolicy(customer_id="acme_test", action=action, approver_role=policy, conditions={}))
        await session.commit()
        token = await open_staff_session(
            session, user_id="viewer", customer_id="acme_test", platform_admin=False, embedded=embedded
        )
    headers = {"X-Staff-Session": token}
    created = await client.post("/staff/conversations", headers=headers, json={"agent_name": "office-assistant"})
    conversation = created.json()["id"]
    async with application.state.session_factory() as session:
        row = await create_approval(
            session, customer_id="acme_test", agent_name="office-assistant", conversation_id=conversation,
            run_id=None, action=action, payload={"args": {}, "_user_id": requester}, summary="Do it",
        )
        await session.commit()
        approval = row.id
    return client, headers, f"/staff/conversations/{conversation}/messages", approval


async def _offered(client, headers, url) -> bool:
    shown = await client.get(url, headers=headers)
    assert shown.status_code == 200, shown.text
    [line] = shown.json()["approvals"]
    return line["can_decide"]


@pytest.mark.parametrize(
    ("case", "allowed"),
    [
        ({"role": "admin"}, True),
        ({"role": "admin", "embedded": True}, True),
        ({"role": "manager", "policy": "manager"}, True),
        ({"role": "manager", "policy": "manager", "requester": "viewer"}, True),
        ({"role": "manager", "policy": "manager", "requester": "viewer", "action": "email_send"}, False),
        ({"role": "staff"}, False),
        ({"role": "staff", "requester": "viewer"}, False),
        ({"role": "staff", "policy": "manager", "embedded": True}, False),
    ],
)
async def test_buttons_are_offered_only_to_an_approver(api, case, allowed):
    client, headers, url, approval = await _chat(api, **case)
    assert await _offered(client, headers, url) is allowed
    # The flag agrees with what the approve endpoint does.
    decided = await client.post(f"/staff/approvals/{approval}/approve", headers=headers, json={"edits": {}})
    assert (decided.status_code == 200) is allowed, decided.text


async def test_a_decided_item_offers_nothing(api):
    client, headers, url, approval = await _chat(api, role="admin")
    rejected = await client.post(f"/staff/approvals/{approval}/reject", headers=headers, json={"reason": ""})
    assert rejected.status_code == 200
    assert await _offered(client, headers, url) is False
