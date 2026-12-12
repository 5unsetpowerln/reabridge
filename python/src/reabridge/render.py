"""Rendering a project to a file."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from .files import check_path, make_directory_of, split_path
from .values import Error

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


async def render(project: Project, path: str | os.PathLike[str]) -> None:
    path = check_path(path, ".wav")
    directory, name = split_path(path)
    name = name[: -len(".wav")]
    if "$" in name:
        raise ValueError("REAPER would replace what follows a $ in the file name")
    r = project._raw
    if await r.file_exists(path):  # REAPER would ask the user whether to overwrite it, and wait
        raise Error(f"{path} already exists")
    await make_directory_of(r, path)

    texts = {"RENDER_FILE": directory, "RENDER_PATTERN": name, "RENDER_FORMAT": _WAV_24_BIT}
    length, *before = await project._read(
        lambda r, handle: [
            r.GetProjectLength(handle),
            *(r.GetSetProjectInfo_String(handle, key, "", False) for key in texts),
            *(r.GetSetProjectInfo(handle, key, 0.0, False) for key in _MASTER_MIX),
        ]
    )
    if length <= 0:
        raise Error("there is nothing to render: the project is empty")

    batch, handle = await project._batch()
    # The settings belong to the user, so they are put back afterwards.
    for (key, value), (_, old) in zip(texts.items(), before):
        batch.attempt.GetSetProjectInfo_String(handle, key, value, True)
        batch.cleanup.GetSetProjectInfo_String(handle, key, old, True)
    for (key, value), old in zip(_MASTER_MIX.items(), before[len(texts) :]):
        batch.attempt.GetSetProjectInfo(handle, key, value, True)
        batch.cleanup.GetSetProjectInfo(handle, key, old, True)
    # REAPER renders the project in front, even when the command is given another one.
    in_front = batch.check.EnumProjects(-1)
    batch.attempt.SelectProjectInstance(handle)
    batch.attempt.Main_OnCommand(_RENDER_WITH_LAST_SETTINGS, 0)
    batch.cleanup.SelectProjectInstance(in_front)
    await batch.run()
    if not await r.file_exists(path):
        raise Error(f"REAPER did not write {path}")
