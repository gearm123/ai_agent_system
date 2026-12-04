"""Choose the mock or live company backend."""

from __future__ import annotations

from app.config import Settings
from app.connectors.company_api_client import LiveCompanyApi
from app.connectors.mock_company_api import MockCompanyApi


def get_company_api(settings: Settings) -> MockCompanyApi | LiveCompanyApi:
    if settings.company_api_mode.strip().lower() == "live":
        return LiveCompanyApi(settings)
    return MockCompanyApi(dataset=settings.company_api_dataset)
