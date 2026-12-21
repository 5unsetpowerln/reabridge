"""Opening and saving project files.

REAPER shows an error and waits for someone to close it when a file cannot be opened or saved, so
what can go wrong is looked for first.
"""

from __future__ import annotations

import asyncio
import itertools
import ntpath
import os
import posixpath
import re
from typing import TYPE_CHECKING

from . import raw
from .values import Error, check_text

if TYPE_CHECKING:
    from .project import Project

_NEW_PROJECT_TAB = 40859
_NAME_THE_PROJECT = 8  # without it, Main_SaveProjectEx writes a copy
_TABS_AT_ONCE = 16
_MILLISECONDS_TO_DELETE = 20000


def _flavor(path: str):
    return posixpath if path.startswith("/") else ntpath


def check_path(path: str | os.PathLike[str], extension: str | None = None) -> str:
    """The absolute path in one spelling, as REAPER takes other spellings for other files.

    REAPER may run on another system than this program, so the path itself tells which it is for.
    """
    path = check_text("path", os.fspath(path))
    if path.startswith("/"):
        path = posixpath.normpath("/" + path.lstrip("/"))
    elif re.match(r"[A-Za-z]:[/\\]|\\\\", path):
        path = ntpath.normpath(path)
    else:
        raise ValueError(f"path must be absolute, not {path!r}")
    if extension and posixpath.splitext(_flavor(path).basename(path))[1].lower() != extension:
        raise ValueError(f"path must end in {extension}, not {path!r}")
    return path


def same_file(path: str) -> str:
    """What two paths of the same file have in common: on Windows, letter case does not count."""
    return _flavor(path).normcase(path)


def split_path(path: str) -> tuple[str, str]:
    return _flavor(path).split(path)


def join_path(path: str, *names: str) -> str:
    return _flavor(path).join(path, *names)


async def _is_directory(r: raw.Reaper, path: str) -> bool:
    """Looks at what REAPER lists, as file_exists is true for directories only on some systems."""
    for entries in (r.EnumerateFiles, r.EnumerateSubdirectories):
        await entries(path, -1)  # read the disk again
        if await entries(path, 0):
            return True
    # An empty one is told from a missing one by its parent.
    parent, name = split_path(path)
    normcase = _flavor(path).normcase
    await r.EnumerateSubdirectories(parent, -1)
    for index in itertools.count():
        entry = await r.EnumerateSubdirectories(parent, index)
        if not entry:
            return False
        if normcase(entry) == normcase(name):
            return True


def quote_for_shell(path: str) -> str:
    """For ExecProcess on Linux, which knows both quotation marks, but nothing that would escape one."""
    if '"' in path and "'" in path:
        raise Error(f"REAPER cannot name {path} to another program, as it has both quotation marks")
    return f"'{path}'" if '"' in path else f'"{path}"'


def quote_for_powershell(text: str) -> str:
    """PowerShell takes the curved quotation marks for straight ones."""
    return "'" + re.sub("(['\u2018-\u201b])", r"\1\1", text) + "'"


async def delete_file(r: raw.Reaper, path: str) -> None:
    """Has REAPER run a program that does it, as its API cannot. REAPER stands still meanwhile."""
    if path.startswith("/"):
        command = f"/bin/rm -f -- {quote_for_shell(path)}"
    else:
        command = (
            "powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden "
            f'-Command "Remove-Item -LiteralPath {quote_for_powershell(path)}"'
        )
    await r.ExecProcess(command, _MILLISECONDS_TO_DELETE)
    if await r.file_exists(path):
        raise Error(f"{path} cannot be deleted; another program may have it open")


async def make_directory_of(r: raw.Reaper, path: str) -> None:
    directory, _ = split_path(path)
    # The answer is 0 both for a directory that was there and for one that cannot be made.
    if not await r.RecursiveCreateDirectory(directory, 0) and not await _is_directory(r, directory):
        raise Error(f"REAPER cannot make the directory {directory}")


async def find_tab(r: raw.Reaper, path: str) -> tuple[int, str] | None:
    """The index of the tab the file is open in, and the path as REAPER spells it."""

    def same(other: str) -> bool:
        if path.startswith("/"):
            return posixpath.normpath(other) == path
        return ntpath.normcase(ntpath.normpath(other)) == ntpath.normcase(path)

    for first in itertools.count(0, _TABS_AT_ONCE):
        tabs = await asyncio.gather(*(r.EnumProjects(first + i) for i in range(_TABS_AT_ONCE)))
        for index, (handle, name) in enumerate(tabs, first):
            if handle is None:
                return None
            if name and same(name):
                return index, name


async def open_file(r: raw.Connection, path: str, create: bool) -> None:
    """Has the file open in a tab, which is a new one unless it already was."""
    if await find_tab(r, path):
        return
    batch = await r.batch()
    batch.attempt.Main_OnCommand(_NEW_PROJECT_TAB, 0)
    if await r.file_exists(path):
        batch.attempt.Main_openProject(f"noprompt:{path}")
    elif create:
        await make_directory_of(r, path)
        batch.attempt.Main_SaveProjectEx(batch.require.EnumProjects(-1), path, _NAME_THE_PROJECT)
    else:
        raise Error(f"{path} does not exist")
    await batch.run()
    if not await find_tab(r, path):
        raise Error(f"REAPER did not open {path}")


async def save(project: Project, path: str) -> None:
    r = project._raw
    if path != project.path and await r.file_exists(path):  # REAPER would overwrite it unasked
        raise Error(f"{path} already exists")
    await make_directory_of(r, path)
    await project._read(lambda r, handle: [r.Main_SaveProjectEx(handle, path, _NAME_THE_PROJECT)])
    if not await r.file_exists(path):
        raise Error(f"REAPER did not write {path}")
