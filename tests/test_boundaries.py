"""The core and the agent's tools load without Playwright: only the driver needs it."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_core_loads_without_playwright():
    code = ("import sys; sys.modules['playwright'] = None; sys.modules['playwright.async_api'] = None; "
            "import app.espo, app.state, app.checks, app.tools, app.agent, app.runtime")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
