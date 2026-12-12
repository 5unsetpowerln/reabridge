"""Rendering a project to a file."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .values import Error, check_text

if TYPE_CHECKING:
    from .project import Project

_RENDER_WITH_LAST_SETTINGS = 42230  # "... auto-close render dialog"
_WAV_24_BIT = "ZXZhdxgAAQ=="
_MASTER_MIX = {
    "RENDER_SETTINGS": 0.0,
    "RENDER_BOUNDSFLAG": 1.0,  # the entire project
    "RENDER_CHANNELS": 2.0,
    "RENDER_SRATE": 0.0,  # the project's
    "RENDER_TAILFLAG": 2.0,  # let the sound fade out after the last item
    "RENDER_TAILMS": 1000.0,
    "RENDER_ADDTOPROJ": 0.0,
}


async def render(project: Project, path: str) -> None:
    match = re.fullmatch(r"((?:/|[A-Za-z]:[/\\]).*?)[/\\]?([^/\\]+)\.wav", check_text("path", path), re.I)
    if not match:
        raise ValueError(f"path must be an absolute path that ends in .wav, not {path!r}")
    directory, name = match[1], match[2]
    if "$" in name:
        raise ValueError("REAPER would replace what follows a $ in the file name")
    r, handle = project._raw, project._handle
    if await r.GetProjectLength(handle) <= 0:
        raise Error("there is nothing to render: the project is empty")
    if await r.file_exists(path):  # REAPER would ask the user whether to overwrite it, and wait
        raise Error(f"{path} already exists")

    settings = {"RENDER_FILE": directory, "RENDER_PATTERN": name, "RENDER_FORMAT": _WAV_24_BIT}
    batch = await r.batch()
    # The settings belong to the user, so they are put back afterwards.
    for key, value in settings.items():
        _, before = await r.GetSetProjectInfo_String(handle, key, "", False)
        batch.attempt.GetSetProjectInfo_String(handle, key, value, True)
        batch.cleanup.GetSetProjectInfo_String(handle, key, before, True)
    for key, value in _MASTER_MIX.items():
        before = await r.GetSetProjectInfo(handle, key, 0.0, False)
        batch.attempt.GetSetProjectInfo(handle, key, value, True)
        batch.cleanup.GetSetProjectInfo(handle, key, before, True)
    batch.attempt.Main_OnCommandEx(_RENDER_WITH_LAST_SETTINGS, 0, handle)
    await batch.run()
    if not await r.file_exists(path):
        raise Error(f"REAPER did not write {path}")
