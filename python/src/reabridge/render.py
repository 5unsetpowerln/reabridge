"""Rendering a project to a file, in another REAPER.

The REAPER in use could render only the project in front. Bringing another one there closes the
windows of the effects the user has open, which can crash them, and the user has to wait meanwhile.
So a copy of the project is rendered by a REAPER started apart, which ends when it is done.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from typing import TYPE_CHECKING

from . import apart
from .files import check_path, make_directory_of, open_file, split_path
from .values import Error

if TYPE_CHECKING:
    from .project import Project

_A_COPY = 0  # the option of Main_SaveProjectEx
_RENDER_AS_SET_UP = 42230  # and close the window that shows it
_WAV_24_BIT = "ZXZhdxgAAQ=="
_SECONDS_TO_PREPARE = 2.0  # amplifier simulations that prepare in the background took less than one
_MASTER_MIX = {
    "RENDER_SETTINGS": 0.0,  # also without a delay: REAPER would wait forever when the plug-in has it render
    "RENDER_BOUNDSFLAG": 1.0,  # the entire project
    "RENDER_CHANNELS": 2.0,
    "RENDER_SRATE": 0.0,  # the project's
    "RENDER_TAILFLAG": 2.0,  # let the sound fade out after the last item
    "RENDER_TAILMS": 1000.0,
    "RENDER_ADDTOPROJ": 0.0,
}


async def render(project: Project, paths: Sequence[str | os.PathLike[str]]) -> None:
    files = [check_path(path, ".wav") for path in paths]
    if len({file.lower() for file in files}) < len(files):
        raise ValueError("two of the files are the same")
    if any("$" in split_path(file)[1] for file in files):
        raise ValueError("REAPER would replace what follows a $ in the file name")
    r = project._raw
    for file in files:
        if await r.file_exists(file):  # REAPER would ask the user whether to overwrite it, and wait
            raise Error(f"{file} already exists")
        await make_directory_of(r, file)

    texts = {**_destination(files[0]), "RENDER_FORMAT": _WAV_24_BIT}
    length, *before = await project._read(
        lambda r, handle: [
            r.GetProjectLength(handle),
            *(r.GetSetProjectInfo_String(handle, key, "", False) for key in texts),
            *(r.GetSetProjectInfo(handle, key, 0.0, False) for key in _MASTER_MIX),
        ]
    )
    if length <= 0:
        raise Error("there is nothing to render: the project is empty")

    values = {**texts, **_MASTER_MIX}
    olds = [*(old for _, old in before[: len(texts)]), *before[len(texts) :]]
    settings = {key: (value, old) for (key, value), old in zip(values.items(), olds)}
    async with apart.start(r, lambda copy: _save_copy(project, copy, settings)) as (other, copy):
        await open_file(other, copy, create=False)
        await asyncio.sleep(_SECONDS_TO_PREPARE)
        for file in files:
            for key, value in _destination(file).items():
                await other.GetSetProjectInfo_String(None, key, value, True)
            await other.Main_OnCommand(_RENDER_AS_SET_UP, 0)
            if not await r.file_exists(file):
                raise Error(f"REAPER did not write {file}")


def _destination(file: str) -> dict[str, str]:
    directory, name = split_path(file)
    return {"RENDER_FILE": directory, "RENDER_PATTERN": name[: -len(".wav")]}


async def _save_copy(project: Project, copy: str, settings: dict[str, tuple[str | float, str | float]]) -> None:
    """Saves the project with other render settings, given with the present ones."""
    batch, handle = await project._batch()
    for key, (value, old) in settings.items():
        for reaper, to_set in ((batch.attempt, value), (batch.cleanup, old)):
            function = reaper.GetSetProjectInfo_String if isinstance(value, str) else reaper.GetSetProjectInfo
            function(handle, key, to_set, True)
    batch.attempt.Main_SaveProjectEx(handle, copy, _A_COPY)
    await batch.run()
    if not await project._raw.file_exists(copy):
        raise Error(f"REAPER did not write {copy}")
