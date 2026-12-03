import httpx
import pytest

from app.connectors.company_api_client import LiveCompanyApi
from app.core.registry import Registry
from app.core.runner import run_agent
from app.db.models import CustomerConfig
from app.tools.company_api import register as register_company_api
from tests.conftest import make_settings
from tests.fakes import FakeGemini, text_response
from tests.test_runner import agent_with

pytestmark = pytest.mark.parents("plant")

GUIDE = "GET /v2/stock?sku=<sku> returns {sku, on_hand}. POST /v2/holds reserves stock."
HEADING = "Company API guide:\n"


def live(auth: str | None = None):
    values = {"company_api_mode": "live", "company_api_base_url": "https://erp.example", "company_api_token": "secret"}
    if auth is not None:
        values["company_api_auth"] = auth
    return make_settings(**values)


async def _sent(respx_mock, auth: str | None, params: dict | None = None):
    route = respx_mock.get("https://erp.example/orders/ORD-1").mock(return_value=httpx.Response(200, json={"id": "ORD-1"}))
    await LiveCompanyApi(live(auth)).request("GET", "/orders/ORD-1", params=params)
    assert route.called
    return respx_mock.calls.last.request


@pytest.mark.asyncio
async def test_bearer_is_the_default_auth(respx_mock):
    request = await _sent(respx_mock, None)
    assert request.headers["authorization"] == "Bearer secret"
    request = await _sent(respx_mock, "bearer")
    assert request.headers["authorization"] == "Bearer secret"


@pytest.mark.asyncio
async def test_header_auth_sends_the_token_as_that_header(respx_mock):
    request = await _sent(respx_mock, "header:X-API-Key")
    assert request.headers["x-api-key"] == "secret"
    assert "authorization" not in request.headers


@pytest.mark.asyncio
async def test_query_auth_sends_the_token_as_a_query_parameter(respx_mock):
    request = await _sent(respx_mock, "query:api_key", params={"status": "open"})
    assert request.url.params["api_key"] == "secret"
    assert request.url.params["status"] == "open"
    assert "authorization" not in request.headers


@pytest.mark.asyncio
async def test_basic_auth_sends_the_token_as_username_and_password(respx_mock):
    respx_mock.get("https://erp.example/orders/ORD-1").mock(return_value=httpx.Response(200, json={"id": "ORD-1"}))
    settings = make_settings(company_api_mode="live", company_api_base_url="https://erp.example", company_api_token="ann:pw", company_api_auth="basic")
    await LiveCompanyApi(settings).request("GET", "/orders/ORD-1")
    assert respx_mock.calls.last.request.headers["authorization"] == "Basic YW5uOnB3"


@pytest.mark.asyncio
async def test_none_auth_sends_no_credentials(respx_mock):
    request = await _sent(respx_mock, "none")
    assert "authorization" not in request.headers
    assert "secret" not in str(request.url)


async def _instruction(session, *, guide: str, mode: str = "live", tools: tuple[str, ...] = ("company_api_request",)) -> str:
    session.add(CustomerConfig(
        customer_id="plant",
        company_api_mode=mode,
        company_api_base_url="https://erp.example",
        company_api_guide=guide,
    ))
    await session.commit()
    registry = Registry()
    register_company_api(registry)
    gemini = FakeGemini([text_response("Done.")])
    await run_agent(
        session=session,
        agent=agent_with(*tools),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Hello",
        task=None,
        context=None,
        trigger="chat",
    )
    return gemini.calls[0]["system_instruction"]


@pytest.mark.asyncio
async def test_the_guide_appears_when_the_api_is_live_and_the_guide_is_set(session):
    instruction = await _instruction(session, guide=GUIDE)
    assert HEADING + GUIDE in instruction


@pytest.mark.asyncio
async def test_the_guide_is_cut_to_6000_characters(session):
    instruction = await _instruction(session, guide="x" * 7000)
    assert "x" * 6000 in instruction
    assert "x" * 6001 not in instruction


@pytest.mark.asyncio
async def test_the_guide_is_left_out_when_it_does_not_apply(session):
    assert "Company API guide" not in await _instruction(session, guide=GUIDE, mode="off")


@pytest.mark.asyncio
async def test_the_guide_appears_for_the_demo_mock(session):
    assert HEADING + GUIDE in await _instruction(session, guide=GUIDE, mode="mock")


@pytest.mark.asyncio
async def test_the_guide_is_left_out_for_an_agent_without_the_tool(session):
    assert "Company API guide" not in await _instruction(session, guide=GUIDE, tools=("get_current_datetime",))


@pytest.mark.asyncio
async def test_the_prompt_is_unchanged_without_a_guide(session):
    without = await _instruction(session, guide="")
    assert "Company API guide" not in without
    config = await session.get(CustomerConfig, "plant")
    config.company_api_guide = GUIDE
    await session.commit()
    registry = Registry()
    register_company_api(registry)
    gemini = FakeGemini([text_response("Done.")])
    await run_agent(
        session=session,
        agent=agent_with("company_api_request"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Hello",
        task=None,
        context=None,
        trigger="chat",
    )
    with_guide = gemini.calls[0]["system_instruction"]
    assert with_guide.replace(f"\n\n{HEADING}{GUIDE}", "") == without
