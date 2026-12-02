"""The Playwright driver against a stand-in page: what needs no browser to be checked."""

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeout

from app import pace
from app.espo import ToolError
from app.playwright_driver import PlaywrightDriver


class Covered:
    """A locator whose element never becomes clickable."""

    def __init__(self) -> None:
        self.timeouts: list[int] = []

    def locator(self, css):
        return self

    def filter(self, **kwargs):
        return self

    def nth(self, index):
        return self

    async def click(self, timeout=None):
        self.timeouts.append(timeout)
        raise PlaywrightTimeout("Timeout exceeded")


@pytest.mark.parametrize("text, said", [("Cancel", "the 'Cancel' button"), (None, "the element button.x")])
async def test_a_click_that_cannot_be_made_gives_up_and_says_why(text, said):
    page = Covered()
    with pytest.raises(ToolError, match=f"{said} is covered or not clickable"):
        await PlaywrightDriver(page).click("button.x", text)
    assert page.timeouts == [pace.ELEMENT_MS]
