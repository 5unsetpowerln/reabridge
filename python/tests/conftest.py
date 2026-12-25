"""The tests delete the tracks of the project in front, so never give them a REAPER someone works in.

They reach REAPER at REABRIDGE_HOST and REABRIDGE_PORT, and run only when its resource directory holds the file
named by MARKER, which marks a REAPER kept for them. `mise run test` starts one with it on Linux. Another REAPER
for tests, such as one for Windows, needs the file put in its resource directory by hand.
"""

import asyncio
import os
import re

import pytest

from reabridge import raw

HOST = os.environ.get("REABRIDGE_HOST", raw.client.DEFAULT_HOST)
PORT = int(os.environ.get("REABRIDGE_PORT", raw.client.DEFAULT_PORT))
MARKER = "reabridge-tests-may-clear-projects"


@pytest.fixture(scope="session", autouse=True)
def only_a_reaper_kept_for_tests():
    """Stops the session before any test when the REAPER to test has no MARKER in its resource directory."""

    async def marked() -> bool:
        async with raw.connect(HOST, PORT) as reaper:
            resource = (await reaper.GetResourcePath()).rstrip("\\/")
            separator = "\\" if "\\" in resource else "/"
            return bool(await reaper.file_exists(resource + separator + MARKER))

    if not asyncio.run(marked()):
        pytest.exit(
            f"the REAPER at {HOST}:{PORT} has no file {MARKER} in its resource directory. The tests delete what"
            " its projects hold, so they run only against a REAPER kept for them",
            returncode=1,
        )


@pytest.fixture
def at_reaper():
    """Spells the path of a file as the REAPER under test does.

    For a REAPER for Windows, run pytest in WSL with --basetemp on a Windows drive (/mnt/c/...).
    """

    def spell(path) -> str:
        drive = re.match(r"/mnt/([a-z])/(.*)", str(path))
        return f"{drive[1].upper()}:\\" + drive[2].replace("/", "\\") if drive else str(path)

    return spell
