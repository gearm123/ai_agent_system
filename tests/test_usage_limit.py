"""The monthly AI usage limit: prices by date, warnings, blocking, top-ups and the month rollover."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import usage_limit
from app.core.run_log import PRICE_SCHEDULE, SELECTABLE_MODELS, call_cost, price_for, scheduled_price
from app.core.runner import run_agent
from app.db.models import AgentRun, Conversation, Customer, GeminiCall, Notification, User
from app.db.repositories import create_conversation, create_run, save_customer
from tests.conftest import make_settings, seed_parents
from tests.fakes import FakeGemini, text_response
from tests.test_runner import agent_with

pytestmark = pytest.mark.asyncio

JUNE = datetime(2027, 6, 10, 9, 0, tzinfo=timezone.utc)
JULY = datetime(2027, 7, 10, 9, 0, tzinfo=timezone.utc)
NOW = datetime.now(timezone.utc)
RATE = 4.0  # shekels per dollar, so a limit of 100 shekels is 25 dollars
SETTINGS = make_settings(ils_per_usd=RATE)


async def company(session, limit=100.0, topup=None) -> Customer:
    await seed_parents(session)
    row = Customer(id="acme", name="Acme", monthly_limit_ils=limit)
    session.add(row)
    session.add(User(id="platform-1", customer_id=None, name="Pat", role="platform_admin", email="pat@example.com", active=True, allowed_agents=[]))
    session.add(User(id="admin-1", customer_id="acme", name="Ada", role="admin", email="ada@example.com", active=True, allowed_agents=[]))
    await session.commit()
    return row


async def spend(session, ils: float, when: datetime = JUNE, customer_id="acme") -> None:
    """Record a Gemini call that cost this many shekels."""
    conversation = await create_conversation(session, customer_id=customer_id, agent_name="office-assistant", user_id="u", trigger="chat")
    run = await create_run(session, customer_id=customer_id, agent_name="office-assistant", conversation_id=conversation.id, trigger="chat")
    session.add(GeminiCall(
        run_id=run.id, conversation_id=conversation.id, call_number=1, started_at=when, finished_at=when,
        model="gemini-2.5-flash", cost=ils / RATE,
    ))
    await session.commit()


async def notices(session, user_id: str) -> list[str]:
    rows = await session.execute(
        select(Notification).where(Notification.user_id == user_id, Notification.template == "usage_notice", Notification.channel == "in_app")
    )
    return [row.body for row in rows.scalars()]


async def ask(session, gemini, *, user_id="dana", message="hello", conversation_id=None):
    return await run_agent(
        session=session, agent=agent_with(), settings=SETTINGS, registry=__import__("app.core.registry", fromlist=["Registry"]).Registry(),
        gemini=gemini, agents={}, conversation_id=conversation_id, customer_id="acme", user_id=user_id,
        message=message, task=None, context=None, trigger="chat",
    )


async def test_no_limit_leaves_everything_as_it_was(session):
    row = await company(session, limit=None)
    await spend(session, 5000)
    gemini = FakeGemini([text_response("Hi")])
    result = await ask(session, gemini)
    assert result.status == "completed" and result.reply == "Hi"
    usage = await usage_limit.evaluate(session, SETTINGS, row, now=JUNE)
    assert not usage.enabled and not usage.blocked
    assert await notices(session, "platform-1") == [] and await notices(session, "admin-1") == []


async def test_a_new_company_gets_the_default_and_the_env_override_works(session, monkeypatch):
    monkeypatch.delenv("DEFAULT_MONTHLY_LIMIT_ILS", raising=False)
    get_settings.cache_clear()
    try:
        first = await save_customer(session, customer_id="one", name="One", agents=[], sources=[])
        assert first.monthly_limit_ils == 30
        monkeypatch.setenv("DEFAULT_MONTHLY_LIMIT_ILS", "125")
        get_settings.cache_clear()
        second = await save_customer(session, customer_id="two", name="Two", agents=[], sources=[])
        assert second.monthly_limit_ils == 125
        monkeypatch.setenv("DEFAULT_MONTHLY_LIMIT_ILS", "0")
        get_settings.cache_clear()
        third = await save_customer(session, customer_id="three", name="Three", agents=[], sources=[])
        assert third.monthly_limit_ils is None
        await save_customer(session, customer_id="one", name="One renamed", agents=[], sources=[])
        assert (await session.get(Customer, "one")).monthly_limit_ils == 30  # saving again keeps the company's own value
    finally:
        get_settings.cache_clear()


async def test_usage_is_converted_to_shekels_and_counts_only_this_month(session):
    row = await company(session)
    await spend(session, 10, JUNE)
    await spend(session, 20, JUNE)
    await spend(session, 500, JULY)  # another month
    usage = await usage_limit.current_usage(session, SETTINGS, row, JUNE)
    assert usage.usage_usd == pytest.approx(7.5)
    assert usage.usage_ils == pytest.approx(30.0)
    assert usage.percent == pytest.approx(30.0)
    assert (await usage_limit.current_usage(session, make_settings(ils_per_usd=3.7), row, JUNE)).usage_ils == pytest.approx(27.75)


async def test_the_month_is_the_calendar_month_in_jerusalem():
    key, start, end = usage_limit.month_window(datetime(2027, 5, 31, 21, 30, tzinfo=timezone.utc))  # 00:30 on 1 June there
    assert key == "2027-06"
    assert start == datetime(2027, 5, 31, 21, 0, tzinfo=timezone.utc)
    assert end == datetime(2027, 6, 30, 21, 0, tzinfo=timezone.utc)
    assert usage_limit.month_window(datetime(2027, 12, 20, tzinfo=timezone.utc))[0] == "2027-12"
    assert usage_limit.month_window(datetime(2027, 12, 20, tzinfo=timezone.utc))[2].year == 2027


async def test_warnings_at_60_and_90_are_each_sent_once(session):
    row = await company(session)
    await spend(session, 59)
    await usage_limit.evaluate(session, SETTINGS, row, now=JUNE)
    assert await notices(session, "platform-1") == []
    await spend(session, 2)  # 61
    for _ in range(3):
        await usage_limit.evaluate(session, SETTINGS, row, now=JUNE)
    for user in ("platform-1", "admin-1"):
        sent = await notices(session, user)
        assert len(sent) == 1 and "61%" in sent[0] and "next month" in sent[0] and "בתחילת החודש הבא" in sent[0]
    await spend(session, 30)  # 91
    for _ in range(2):
        await usage_limit.evaluate(session, SETTINGS, row, now=JUNE)
    for user in ("platform-1", "admin-1"):
        sent = await notices(session, user)
        assert len(sent) == 2 and "91%" in sent[-1]
    assert not any("80%" in body for body in await notices(session, "admin-1"))


async def test_platform_admins_are_also_emailed_when_smtp_is_set(session):
    row = await company(session)
    await spend(session, 65)
    await usage_limit.evaluate(session, make_settings(ils_per_usd=RATE, smtp_host="smtp.example.com", smtp_from="x@example.com"), row, now=JUNE)
    channels = {
        (item.user_id, item.channel)
        for item in (await session.execute(select(Notification).where(Notification.template == "usage_notice"))).scalars()
    }
    assert channels == {("platform-1", "in_app"), ("platform-1", "email"), ("admin-1", "in_app")}


async def test_jumping_past_both_levels_sends_only_the_90_one(session):
    row = await company(session)
    await spend(session, 95)
    await usage_limit.evaluate(session, SETTINGS, row, now=JUNE)
    for user in ("platform-1", "admin-1"):
        sent = await notices(session, user)
        assert len(sent) == 1 and "95%" in sent[0]
    await usage_limit.evaluate(session, SETTINGS, row, now=JUNE)
    assert len(await notices(session, "admin-1")) == 1


async def test_at_100_percent_a_staff_request_is_refused_in_its_language(session):
    await company(session)
    await spend(session, 100, NOW)
    gemini = FakeGemini([text_response("should not be used")])
    english = await ask(session, gemini, message="what is open today?")
    assert english.status == "limit_reached"
    assert "monthly AI usage limit" in english.reply and "platform admin" in english.reply
    hebrew = await ask(session, gemini, message="מה פתוח היום?")
    assert "מכסת השימוש החודשית" in hebrew.reply and "מנהל הפלטפורמה" in hebrew.reply
    assert gemini.calls == []


async def test_at_100_percent_a_visitor_gets_a_polite_message_and_the_team_is_told(session):
    await company(session)
    await spend(session, 100, NOW)
    gemini = FakeGemini([text_response("should not be used")])
    result = await ask(session, gemini, user_id=None, message="Do you have rooms?")
    assert result.status == "limit_reached" and gemini.calls == []
    assert "unavailable right now" in result.reply and "email" in result.reply
    conversation = await session.get(Conversation, result.conversation_id)
    assert conversation.handled_by == "human"  # the existing handoff: the lead is not lost
    hebrew = await ask(session, gemini, user_id=None, message="יש חדרים?")
    assert "אינו זמין כרגע" in hebrew.reply


async def test_platform_admins_hear_about_100_percent_once_a_month(session):
    await company(session)
    await spend(session, 100, NOW)
    gemini = FakeGemini([])
    for _ in range(3):
        await ask(session, gemini)
    full = [body for body in await notices(session, "platform-1") if "has been reached" in body]
    assert len(full) == 1 and "מכסת השימוש החודשית" in full[0]
    assert not [body for body in await notices(session, "admin-1") if "has been reached" in body]


async def test_a_run_already_going_is_not_cut(session):
    row = await company(session)

    async def cross(_fake):
        await spend(session, 400, NOW)  # the limit is passed while the run is working

    gemini = FakeGemini([text_response("All done")], on_generate=cross)
    result = await ask(session, gemini)
    assert result.status == "completed" and result.reply == "All done"
    assert (await usage_limit.evaluate(session, SETTINGS, row)).blocked
    again = await ask(session, FakeGemini([text_response("no")]))
    assert again.status == "limit_reached"


async def test_a_top_up_unblocks_and_lets_warnings_fire_again(session):
    row = await company(session)
    await spend(session, 120)
    assert (await usage_limit.evaluate(session, SETTINGS, row, now=JUNE)).blocked
    assert len(await notices(session, "platform-1")) == 2  # the 90% warning and the 100% notice
    usage = await usage_limit.set_limits(session, SETTINGS, row, limit=100, topup=100, now=JUNE)  # 120 of 200 = 60%
    assert not usage.blocked and usage.cap == 200
    assert (row.usage_alerts or {}).get("levels") == [60]
    await spend(session, 65)  # 185 of 200 = 92%: the 90% warning fires again
    await usage_limit.evaluate(session, SETTINGS, row, now=JUNE)
    assert "92%" in (await notices(session, "admin-1"))[-1]
    # a top-up applies to its own month only
    assert (await usage_limit.current_usage(session, SETTINGS, row, JULY)).cap == 100


async def test_a_new_month_starts_from_zero_and_warns_again(session):
    row = await company(session)
    await spend(session, 95, JUNE)
    await usage_limit.set_limits(session, SETTINGS, row, limit=100, topup=50, now=JUNE)
    await usage_limit.evaluate(session, SETTINGS, row, now=JUNE)
    count = len(await notices(session, "admin-1"))
    july = await usage_limit.evaluate(session, SETTINGS, row, now=JULY)
    assert july.usage_ils == 0 and july.cap == 100 and not july.blocked
    await spend(session, 65, JULY)
    await usage_limit.evaluate(session, SETTINGS, row, now=JULY)
    assert len(await notices(session, "admin-1")) == count + 1
    assert row.usage_alerts["month"] == "2027-07"


async def test_prices_change_on_new_year_and_can_be_overridden(session, monkeypatch):
    before = datetime(2026, 12, 31, 21, 59, tzinfo=timezone.utc)  # 23:59 in Jerusalem
    after = datetime(2026, 12, 31, 22, 0, tzinfo=timezone.utc)  # midnight in Jerusalem
    monkeypatch.setitem(PRICE_SCHEDULE, "test-model", [("2000-01-01", 0.75, 0.075, 3.75), ("2027-01-01", 1.50, 0.15, 7.50)])
    assert scheduled_price("gemini-2.5-flash", before) == scheduled_price("gemini-2.5-flash", after) == (0.30, 0.03, 2.50)
    assert scheduled_price("test-model", before) == (0.75, 0.075, 3.75)
    assert scheduled_price("test-model", after) == (1.50, 0.15, 7.50)
    tokens = {"input": 1_000_000, "output": 1_000_000, "thinking": 0, "cached": 0}
    assert call_cost(tokens, await price_for(session, "test-model", before)) == pytest.approx(4.50)
    assert call_cost(tokens, await price_for(session, "test-model", after)) == pytest.approx(9.00)
    assert scheduled_price("gemini-2.5-flash-lite", after) == (0.10, 0.01, 0.40)
    monkeypatch.setenv("MODEL_PRICES_JSON", '{"gemini-2.5-flash": {"input": 2, "output": 10}}')
    get_settings.cache_clear()
    try:
        assert scheduled_price("gemini-2.5-flash", before) == (2.0, 0.2, 10.0)
    finally:
        monkeypatch.delenv("MODEL_PRICES_JSON")
        get_settings.cache_clear()


async def test_the_30_shekel_default_and_the_default_model_for_a_new_company(session, monkeypatch):
    monkeypatch.delenv("DEFAULT_MONTHLY_LIMIT_ILS", raising=False)
    monkeypatch.delenv("DEFAULT_COMPANY_MODEL", raising=False)
    get_settings.cache_clear()
    try:
        row = await save_customer(session, customer_id="fresh", name="Fresh", agents=[], sources=[])
        assert row.monthly_limit_ils == 30 and row.ai_model == "gemini-2.5-flash"
        monkeypatch.setenv("DEFAULT_COMPANY_MODEL", "gemini-3.8-flash")
        get_settings.cache_clear()
        assert (await save_customer(session, customer_id="b", name="B", agents=[], sources=[])).ai_model == "gemini-3.8-flash"
        monkeypatch.setenv("DEFAULT_COMPANY_MODEL", "made-up-model")  # no price, so never used
        get_settings.cache_clear()
        assert (await save_customer(session, customer_id="c", name="C", agents=[], sources=[])).ai_model == "gemini-2.5-flash"
    finally:
        get_settings.cache_clear()


async def test_only_priced_models_are_selectable():
    assert SELECTABLE_MODELS == ("gemini-2.5-flash", "gemini-3.8-flash", "gemini-4-carbon", "gemini-3.1-pro-preview")
    assert all(scheduled_price(name) is not None for name in SELECTABLE_MODELS)
    assert scheduled_price("gemini-3.1-pro-preview") == (2.00, 0.20, 12.00)
    assert scheduled_price("gemini-4-carbon") == (4.00, 0.20, 20.00)


async def test_the_price_of_gemini_3_8_flash_changes_on_new_year():
    assert scheduled_price("gemini-3.8-flash", datetime(2026, 12, 31, 21, 59, tzinfo=timezone.utc)) == (0.75, 0.075, 3.75)
    assert scheduled_price("gemini-3.8-flash", datetime(2026, 12, 31, 22, 0, tzinfo=timezone.utc)) == (1.50, 0.15, 7.50)


async def run_model(session, agent, user_id="dana"):
    gemini = FakeGemini([text_response("ok")])
    from app.core.registry import Registry

    result = await run_agent(
        session=session, agent=agent, settings=SETTINGS, registry=Registry(), gemini=gemini, agents={},
        conversation_id=None, customer_id="acme", user_id=user_id, message="hi", task=None, context=None, trigger="chat",
    )
    return gemini.calls[0]["model"], result


async def test_a_company_model_applies_to_every_agent_from_the_next_run(session):
    from dataclasses import replace

    row = await company(session, limit=None)
    assert row.ai_model == "gemini-2.5-flash"  # an existing company runs as before
    assert (await run_model(session, replace(agent_with(), model="gemini-3.1-pro-preview")))[0] == "gemini-2.5-flash"
    row.ai_model = "gemini-3.8-flash"
    await session.commit()
    for name in ("office-assistant", "website-assistant", "admin-assistant"):
        assert (await run_model(session, replace(agent_with(), name=name, model="gemini-2.5-flash")))[0] == "gemini-3.8-flash"
    row.ai_model = "not-a-priced-model"  # never reaches a run
    await session.commit()
    assert (await run_model(session, replace(agent_with(), model="gemini-2.5-flash")))[0] == "gemini-2.5-flash"


async def test_dating_coach_keeps_its_own_model(session):
    from dataclasses import replace

    row = await company(session, limit=None)
    row.ai_model = "gemini-3.8-flash"
    await session.commit()
    coach = replace(agent_with(), name="dating-coach", model="gemini-4-carbon")
    assert (await run_model(session, coach))[0] == SETTINGS.dating_coach_model


async def test_helper_calls_keep_their_models():
    settings = make_settings()
    assert (settings.gemini_expansion_model, settings.gemini_summary_model, settings.gemini_folder_model) == ("gemini-3.5-flash-lite",) * 3
    assert settings.gemini_extract_model == settings.gemini_file_model == "gemini-2.5-flash"
    assert settings.gemini_embedding_model == "gemini-embedding-001"


async def test_usage_uses_the_price_of_the_model_the_run_used(session):
    from dataclasses import replace

    row = await company(session, limit=100)
    costs = {}
    for model in ("gemini-2.5-flash", "gemini-4-carbon"):
        row.ai_model = model
        await session.commit()
        _, result = await run_model(session, agent_with())
        call = (await session.execute(select(GeminiCall).where(GeminiCall.run_id == result.run_id))).scalars().one()
        assert call.model == model
        costs[model] = call.cost
    assert costs["gemini-2.5-flash"] == pytest.approx((5 * 0.30 + 3 * 2.50) / 1e6)
    assert costs["gemini-4-carbon"] == pytest.approx((5 * 4.00 + 3 * 20.00) / 1e6)
    assert costs["gemini-4-carbon"] > costs["gemini-2.5-flash"]
    usage = await usage_limit.current_usage(session, SETTINGS, row)
    assert usage.usage_usd == pytest.approx(sum(costs.values()))
