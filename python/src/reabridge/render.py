"""Rendering a project to a file, in another REAPER.

The REAPER in use could render only the project in front. Bringing another one there closes the
windows of the effects the user has open, which can crash them, and the user has to wait meanwhile.
So a copy of the project is rendered by a REAPER of its own, which ends when it is done. On Windows
that one runs on another desktop, as it would come to the front and take what the user types.
"""

from __future__ import annotations

import asyncio
import itertools
import os
from pathlib import Path
from typing import TYPE_CHECKING

import capnp

from .files import check_path, join_path, make_directory_of, split_path
from .values import Error, is_outdated

if TYPE_CHECKING:
    from .project import Project

_A_COPY = 0  # the option of Main_SaveProjectEx
_NO_WAIT_MINIMIZED = -2  # the timeout of ExecProcess
_WAV_24_BIT = "ZXZhdxgAAQ=="
_WAIT_FOR_EFFECTS = 16 << 16
_MASTER_MIX = {
    "RENDER_SETTINGS": float(_WAIT_FOR_EFFECTS),
    "RENDER_DELAY": 2.0,  # seconds; amplifier simulations that prepare in the background took less than one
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

    values = {**texts, **_MASTER_MIX}
    olds = [*(old for _, old in before[: len(texts)]), *before[len(texts) :]]
    copy = await _save_copy(project, {key: (value, old) for (key, value), old in zip(values.items(), olds)})
    problem = join_path(split_path(copy)[0], "problem.txt")
    await r.ExecProcess(_command(await r.GetExePath(), await r.get_ini_file(), copy, path, problem), _NO_WAIT_MINIMIZED)
    while await r.file_exists(copy):  # it is deleted when the other REAPER is done
        await asyncio.sleep(0.05)
    if await r.file_exists(problem):
        answer = await r.ExecProcess(f'cmd.exe /d /s /c "chcp 65001 >nul & type "{problem}" & del "{problem}""', 5000)
        raise Error(f"the REAPER that renders did not write {path}: {(answer or '').partition(chr(10))[2].strip()}")
    if not await r.file_exists(path):
        raise Error(f"REAPER did not write {path}")


async def _save_copy(project: Project, settings: dict[str, tuple[str | float, str | float]]) -> str:
    """Saves the project with other render settings, given with the present ones, and returns where.

    REAPER lists the copy among the recent projects of the user, so its name is the same each time,
    unless another render is using that.
    """
    r = project._raw
    for number in itertools.count(1):
        directory = join_path(await r.GetResourcePath(), "reabridge", f"render-{number}")
        copy = join_path(directory, "copy.rpp")
        await make_directory_of(r, copy)
        batch, handle = await project._batch()
        batch.check.EnumerateFiles(directory, -1)  # read the disk again
        (await batch.expect(None)).EnumerateFiles(directory, 0)
        for key, (value, old) in settings.items():
            for reaper, to_set in ((batch.attempt, value), (batch.cleanup, old)):
                function = reaper.GetSetProjectInfo_String if isinstance(value, str) else reaper.GetSetProjectInfo
                function(handle, key, to_set, True)
        batch.attempt.Main_SaveProjectEx(handle, copy, _A_COPY)
        try:
            await batch.run()
        except capnp.KjException as e:
            if is_outdated(e):
                continue
            raise
        if not await r.file_exists(copy):
            raise Error(f"REAPER did not write {copy}")
        return copy
    raise AssertionError


def _command(directory: str, ini: str, copy: str, output: str, problem: str) -> str:
    """Renders the copy and then deletes it.

    The plug-in in the other REAPER gets a port of its own, as on Windows both could listen on one.
    """
    options = "-newinst -nosplash -noactivate -ignoreerrors"
    if copy.startswith("/"):
        # ExecProcess knows both quotation marks, but nothing that would escape one.
        script = f'REABRIDGE_LISTEN=127.0.0.1:0 "$0" {options} -cfgfile "$1" -renderproject "$2"; rm -f "$2"'
        paths = (f"{directory}/reaper", ini, copy)
        return " ".join([f"/bin/sh -c '{script}'", *(f"'{path}'" if '"' in path else f'"{path}"' for path in paths)])
    script = Path(__file__).with_name("render_hidden.ps1").read_text(encoding="utf-8").replace('"', '\\"')
    values = (f"{directory}\\reaper.exe", options, ini, copy, output, problem)
    arguments = " ".join("'" + value.replace("'", "''") + "'" for value in values)
    return f'powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command "& {{{script}}} {arguments}"'
