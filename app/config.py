"""Where the CRM is and how to enter it: one place for every script.

Reads .env from the repository root; variables already set in the environment win.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from playwright.async_api import Page

from app.espo import EspoTools
from app.playwright_driver import PlaywrightDriver

PUBLIC_URL = "https://demo.us.espocrm.com/"      # logs in with a button, no password
STAND_URL = "http://localhost:8080/"             # stand/docker-compose.yml
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def crm_from_env(public: bool = False) -> tuple[str, str | None, str | None]:
    """(address, username, password) of the public demo or the local stand."""
    load_dotenv(ENV_FILE)
    if public:
        return PUBLIC_URL, None, None
    return (os.getenv("STAND_URL", STAND_URL),
            os.getenv("STAND_ADMIN_USERNAME", "admin"),
            os.getenv("STAND_ADMIN_PASSWORD", "admin-local"))


def espo_from_env(page: Page, public: bool = False) -> EspoTools:
    """The core over this browser page, for the public demo or the local stand."""
    url, username, password = crm_from_env(public)
    return EspoTools(PlaywrightDriver(page), url, username, password)
