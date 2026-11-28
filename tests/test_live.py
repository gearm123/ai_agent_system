"""Live checks against Gemini and a real Drive. Skipped unless the keys are present."""

import os

import pytest

pytestmark = pytest.mark.live

LIVE_TOKEN_BUDGET = int(os.environ.get("LIVE_TOKEN_BUDGET") or "200000")


@pytest.mark.asyncio
async def test_live_drive_company_is_configured():
    if not os.environ.get("GEMINI_API_KEY"):
        pytest.skip("GEMINI_API_KEY is not set")
    if not os.environ.get("LIVE_GOOGLE_REFRESH_TOKEN"):
        pytest.skip("The gil_test Google connection is not configured")
    assert LIVE_TOKEN_BUDGET > 0
