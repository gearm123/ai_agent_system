from app.companies import CompanyCredentials, overlay
from app.core.permissions import path_allowed
from app.core.types import AgentPermissions
from tests.conftest import make_settings
from tests.test_tools import context


def test_agent_without_code_paths_uses_company_paths():
    company = CompanyCredentials(customer_id="acme", company_api_paths=["/v2/stock", "orders"])
    settings = overlay(make_settings(), company)
    generic = context(settings, permissions=AgentPermissions())
    assert path_allowed(generic, "/v2/stock/SKU-1")
    assert path_allowed(generic, "/orders")
    assert not path_allowed(generic, "/v2/payroll")
    pinned = context(settings, permissions=AgentPermissions(company_api_paths=["/only"]))
    assert path_allowed(pinned, "/only/1")
    assert not path_allowed(pinned, "/v2/stock")
    assert not path_allowed(context(make_settings(), permissions=AgentPermissions()), "/v2/stock")
