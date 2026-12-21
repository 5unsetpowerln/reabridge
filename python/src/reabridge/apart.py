"""Starting another REAPER, apart from the one in use, which ends with the connection to it.

It has the effects and the license of the one in use, as it runs on a copy of its settings in the same
directory. Its audio device is one without sound: some instruments leave out sounds for as long as no
audio has run, as when REAPER only renders (MODO DRUM then plays a snare without its stick and wires).
On Windows it runs on another desktop, as it would come to the front and take what the user types.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import capnp

from . import raw
from .files import join_path, make_directory_of, quote_for_powershell, quote_for_shell, split_path
from .values import Error

_NO_WAIT_MINIMIZED = -2  # the timeout of ExecProcess
_PORTS = range(20000, 32000)  # below those that systems hand out themselves
_SECONDS_TO_START = 90  # the scripts know it too
_SECONDS_TO_BE_SEEN = 0.5  # the scripts look for the connection now and then
_SECONDS_TO_ANSWER = 0.5  # for a port in use; a firewall may let a free one not answer at all
_PORTS_TO_TRY = 20


@contextlib.asynccontextmanager
async def start(
    r: raw.Connection, save_copy: Callable[[str], Awaitable[None]] | None = None
) -> AsyncIterator[tuple[raw.Connection, str]]:
    """Gives the connection to the other REAPER, and the path save_copy got, whose file is deleted at the end."""
    ini = await r.get_ini_file()
    directory, _ = split_path(ini)
    port = await _free_port(r, directory)
    own = join_path(directory, f"reabridge-{port}.ini")
    copy = join_path(directory, "reabridge", f"copy-{port}.rpp")
    problem = join_path(directory, "reabridge", f"problem-{port}.txt")
    await make_directory_of(r, copy)
    if save_copy:
        await save_copy(copy)
    await r.ExecProcess(_command(await r.GetExePath(), ini, own, port, copy, problem), _NO_WAIT_MINIMIZED)
    try:
        async with contextlib.AsyncExitStack() as stack:
            other = await _reach(stack, r.host, port, own)
            seen = time.monotonic() + _SECONDS_TO_BE_SEEN
            try:
                yield other, copy
            finally:
                await asyncio.sleep(max(0.0, seen - time.monotonic()))
    except Exception as e:
        if text := await _take_text(r, problem):
            raise Error(f"the REAPER started apart did not go on: {text}") from e
        raise


async def _free_port(r: raw.Connection, directory: str) -> int:
    """A port that no other REAPER apart of the same settings has, and on which nothing answers."""
    for _ in range(_PORTS_TO_TRY):
        port = random.choice(_PORTS)
        if await r.file_exists(join_path(directory, f"reabridge-{port}.ini")):
            continue
        try:
            async with asyncio.timeout(_SECONDS_TO_ANSWER):
                _, writer = await asyncio.open_connection(r.host, port)
        except (OSError, TimeoutError):
            return port
        writer.close()
    raise Error(f"no port from {_PORTS.start} to {_PORTS.stop - 1} was free at {r.host}")


async def _reach(stack: contextlib.AsyncExitStack, host: str, port: int, own: str) -> raw.Connection:
    end = time.monotonic() + _SECONDS_TO_START
    while time.monotonic() < end:
        try:
            async with asyncio.timeout(1):
                other = await stack.enter_async_context(raw.connect(host, port))
        except (OSError, TimeoutError, capnp.KjException):
            await asyncio.sleep(0.1)
            continue
        if await other.get_ini_file() != own:
            break
        return other
    raise Error(f"the REAPER started apart does not answer at {host}:{port}; a firewall may be in the way")


async def _take_text(r: raw.Connection, path: str) -> str:
    """The text of a file that only REAPER for Windows gets, which is then deleted."""
    if not await r.file_exists(path):
        return ""
    answer = await r.ExecProcess(f'cmd.exe /d /s /c "chcp 65001 >nul & type "{path}" & del "{path}""', 5000)
    return (answer or "").partition("\n")[2].strip()


def _command(directory: str, *values: str | int) -> str:
    texts = [str(value) for value in values]
    if directory.startswith("/"):
        script = Path(__file__).with_name("apart.sh").read_text(encoding="utf-8")
        return " ".join([f"/bin/sh -c '{script}'", *map(quote_for_shell, (f"{directory}/reaper", *texts))])
    script = Path(__file__).with_name("apart.ps1").read_text(encoding="utf-8").replace('"', '\\"')
    arguments = " ".join(map(quote_for_powershell, (f"{directory}\\reaper.exe", *texts)))
    return f'powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command "& {{{script}}} {arguments}"'
