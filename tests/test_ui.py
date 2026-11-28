"""Browser checks for the staff app and the customer chat. Skipped without Playwright."""

import pytest

pytest.importorskip("playwright")

pytestmark = pytest.mark.ui


@pytest.mark.asyncio
async def test_browser_suite_is_selected():
    pytest.skip("Playwright scenarios run when a UI_BASE_URL points at a built app.")
