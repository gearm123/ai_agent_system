import io
import socket
from pathlib import Path

import httpx
import pytest
import respx
from docx import Document
from openpyxl import Workbook

from app.core.types import AgentConfig, AgentPermissions, ToolContext
from app.tools.company_api import get_order, get_purchase_order, search_orders
from app.agents.loader import load_agents
from app.core.registry import Registry
from app.tools import register_all
from app.tools.delegation import _description, capability_line, delegate_to_agent
from app.tools.documents import extract_csv, extract_docx_text, extract_pdf_tables, extract_pdf_text, extract_spreadsheet, extract_text_file
from app.tools.drive import drive_search_files
from app.tools.email_tools import email_list_messages
from app.tools.web import fetch_web_page
from scripts.seed_mock_data import simple_pdf
from tests.conftest import make_settings

FIXTURES = Path(__file__).parent / "fixtures"


def context(settings, **overrides) -> ToolContext:
    values = dict(
        agent_name="customer-support",
        customer_id="plant",
        user_id="user-1",
        conversation_id="conv",
        run_id="run",
        settings=settings,
        session=None,
        permissions=AgentPermissions(),
        context={},
        delegation_depth=0,
        gemini=None,
        registry=None,
        agents={},
    )
    values.update(overrides)
    return ToolContext(**values)


@pytest.mark.asyncio
async def test_customer_support_cannot_see_another_customer():
    settings = make_settings()
    ctx = context(
        settings,
        permissions=AgentPermissions(enforce_customer_scope=True),
        context={"customer_id": "C-100"},
    )
    own = await get_order(ctx, "ORD-2401")
    other = await get_order(ctx, "ORD-2403")
    searched = await search_orders(ctx, customer="C-102")
    assert own["order"]["customer_id"] == "C-100"
    assert other == {"error": "Order not found"}
    assert searched["orders"]
    assert {row["customer_id"] for row in searched["orders"]} == {"C-100"}


@pytest.mark.asyncio
async def test_customer_support_requires_a_customer_id():
    settings = make_settings()
    ctx = context(settings, permissions=AgentPermissions(enforce_customer_scope=True), context={})
    result = await get_order(ctx, "ORD-2401")
    assert "customer_id" in result["error"]


@pytest.mark.asyncio
async def test_purchase_order_used_for_the_invoice_mismatch_demo():
    settings = make_settings()
    result = await get_purchase_order(context(settings), "PO-9001")
    assert result["purchase_order"]["total"] == 10000


def test_document_extractors_read_fixture_files():
    text = extract_text_file((FIXTURES / "sample.txt").read_bytes())
    assert "wear gloves" in text
    assert "כפפות" in text
    csv_rows = extract_csv((FIXTURES / "sample.csv").read_bytes())
    assert csv_rows["headers"] == ["sku", "qty", "price"]
    assert csv_rows["rows"][0][0] == "VLV-200"

    pdf = simple_pdf("Invoice 1001 total 118")
    assert "Invoice 1001" in extract_pdf_text(pdf)
    tables = extract_pdf_tables(pdf)
    assert tables["count"] == 0

    document = Document()
    document.add_paragraph("Contract notice period is 30 days.")
    buffer = io.BytesIO()
    document.save(buffer)
    assert "30 days" in extract_docx_text(buffer.getvalue())

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["sku", "qty"])
    sheet.append(["SNS-4", 3])
    spreadsheet = io.BytesIO()
    workbook.save(spreadsheet)
    parsed = extract_spreadsheet(spreadsheet.getvalue())
    assert parsed["headers"] == ["sku", "qty"]
    assert parsed["rows"][0][0] == "SNS-4"


def test_drive_scope_is_explicit():
    from app.tools.drive import _parents_allowed

    closed = context(make_settings(), permissions=AgentPermissions(drive_folders=["Invoices"]))
    assert _parents_allowed(closed, ["some-folder"]) is False
    opened = context(make_settings(drive_scope="all"), permissions=AgentPermissions(drive_folders=["Invoices"]))
    assert _parents_allowed(opened, ["some-folder"]) is True
    mapped = context(
        make_settings(drive_folders_json='{"Invoices":"folder-invoices"}'),
        permissions=AgentPermissions(drive_folders=["Invoices"]),
    )
    assert _parents_allowed(mapped, ["folder-invoices"]) is True
    assert _parents_allowed(mapped, ["folder-other"]) is False


@pytest.mark.asyncio
async def test_drive_and_email_report_missing_configuration():
    settings = make_settings()
    drive = await drive_search_files(context(settings, permissions=AgentPermissions(drive_folders=["Invoices"])), "invoice")
    mail = await email_list_messages(context(settings))
    assert drive == {"error": "Drive is not configured"}
    assert mail == {"error": "Email is not configured"}


@pytest.mark.asyncio
async def test_delegation_stops_at_depth_two():
    settings = make_settings()
    ctx = context(
        settings,
        delegation_depth=2,
        permissions=AgentPermissions(delegate_agents=["invoice-clerk"]),
        agents={"invoice-clerk": AgentConfig(
            name="invoice-clerk",
            title="",
            description="",
            model=None,
            instructions="",
            tools=[],
            max_steps=2,
            memory_enabled=False,
            temperature=None,
            permissions=AgentPermissions(),
        )},
    )
    result = await delegate_to_agent(ctx, "invoice-clerk", "Match invoice 1882")
    assert "depth" in result["error"]


def test_delegate_descriptions_come_from_tools_and_sources():
    registry = Registry()
    register_all(registry)
    agents = load_agents(registry)
    assert capability_line(agents["email-triage"]) == (
        "read, search and summarize email; draft and send emails (sending needs approval)."
    )
    assert capability_line(agents["office-assistant"]) == (
        "search and read Drive, uploads, Gmail and Calendar; "
        "look up orders, customers, invoices, purchase orders and the business summary; "
        "calculate; set and list reminders; save and search notes; cannot send email."
    )
    text = _description(agents, ["email-triage", "office-assistant"])
    assert "- email-triage: read, search and summarize email" in text
    assert "cannot send email." in text
    assert "draft and send" not in capability_line(agents["office-assistant"])


@pytest.mark.asyncio
async def test_web_fetch_blocks_private_addresses_and_reads_public_html(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        address = "127.0.0.1" if host == "internal.test" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    settings = make_settings()
    blocked = await fetch_web_page(context(settings), "http://internal.test/secret")
    assert blocked == {"error": "That URL is not allowed."}
    assert await fetch_web_page(context(settings), "http://169.254.169.254/latest") == {"error": "That URL is not allowed."}

    with respx.mock:
        respx.get("https://public.test/policy").mock(
            return_value=httpx.Response(200, text="<html><body><article><p>Wear gloves in the workshop.</p></article></body></html>")
        )
        page = await fetch_web_page(context(settings), "https://public.test/policy")
    assert "gloves" in page["text"].lower()


@pytest.mark.asyncio
async def test_live_company_client_uses_http(respx_mock):
    from app.connectors.company_api_client import LiveCompanyApi

    settings = make_settings(company_api_mode="live", company_api_base_url="https://erp.example", company_api_token="secret")
    respx_mock.get("https://erp.example/orders/ORD-1").mock(return_value=httpx.Response(200, json={"id": "ORD-1", "total": 10}))
    client = LiveCompanyApi(settings)
    order = await client.get_order("ORD-1")
    assert order["id"] == "ORD-1"
    assert respx_mock.calls.last.request.headers["authorization"] == "Bearer secret"
