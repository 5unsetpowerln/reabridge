"""The tests delete the tracks of the project in front, so never give them a REAPER someone works in.

They reach REAPER at REABRIDGE_HOST and REABRIDGE_PORT. `mise run test` starts one for them on Linux.
"""

import re

import pytest


@pytest.fixture
def at_reaper():
    """Spells the path of a file as the REAPER under test does.

    For a REAPER for Windows, run pytest in WSL with --basetemp on a Windows drive (/mnt/c/...).
    """

    def spell(path) -> str:
        drive = re.match(r"/mnt/([a-z])/(.*)", str(path))
        return f"{drive[1].upper()}:\\" + drive[2].replace("/", "\\") if drive else str(path)

    return spell
