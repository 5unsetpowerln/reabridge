"""Rendering a project to a file, in another REAPER.

The REAPER in use could render only the project in front. Bringing another one there closes the
windows of the effects the user has open, which can crash them, and the user has to wait meanwhile.
So a copy of the project is rendered by a REAPER started apart, which ends when it is done.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from dataclasses import dataclass

from . import apart, raw
from .files import check_path, delete_file, make_directory_of, open_file, same_file, split_path
from .project import Project, Track
from .values import Error, check_number

_A_COPY = 0  # the option of Main_SaveProjectEx
_RENDER_AS_SET_UP = 42230  # and close the window that shows it
_SECONDS_TO_PREPARE = 2.0  # amplifier simulations that prepare in the background took less than one
_SECONDS_TO_FADE = 1.0  # let the sound fade out after the last item
_SOLO_IN_PLACE = 2.0  # what the soloed tracks send to others is heard too
_PEAK = 2  # what CalculateNormalization measures
_LOUDER_THAN_ANY = 200.0  # dB
_FORMAT = {
    "RENDER_SETTINGS": 0.0,  # the master mix, without a delay: REAPER would wait forever when the plug-in has it render
    "RENDER_BOUNDSFLAG": 0.0,  # from RENDER_STARTPOS to RENDER_ENDPOS
    "RENDER_CHANNELS": 2.0,
    "RENDER_SRATE": 0.0,  # the project's
    "RENDER_TAILFLAG": 0.0,
    "RENDER_ADDTOPROJ": 0.0,
}
_WAV_24_BIT = "ZXZhdxgAAQ=="


@dataclass(frozen=True, init=False)
class Solo:
    """A file for Project.render() in which only these tracks are heard, as with their solo buttons on.

    They sound as they do in the mix: through the folders they are in, what they send to, and the
    master. A folder is heard with the tracks in it. With master_effects=False, the effects of the
    master track are left out, though not its volume and pan.
    """

    path: str | os.PathLike[str]
    tracks: tuple[Track, ...]
    master_effects: bool

    def __init__(self, path: str | os.PathLike[str], *tracks: Track, master_effects: bool = True):
        if not tracks:
            raise ValueError("a Solo needs at least one track")
        for track in tracks:
            if not isinstance(track, Track):
                raise TypeError(f"{track!r} is not a track")
        if not isinstance(master_effects, bool):
            raise TypeError(f"master_effects is True or False, not {master_effects!r}")
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "tracks", tracks)
        object.__setattr__(self, "master_effects", master_effects)


async def render(
    project: Project,
    outputs: Sequence[str | os.PathLike[str] | Solo],
    start: float,
    end: float | None,
    overwrite: bool,
    allow_silence: bool,
) -> None:
    files = [check_path(output.path if isinstance(output, Solo) else output, ".wav") for output in outputs]
    solos = [output.tracks if isinstance(output, Solo) else () for output in outputs]
    through_master = [output.master_effects if isinstance(output, Solo) else True for output in outputs]
    if len({same_file(file) for file in files}) < len(files):
        raise ValueError("two of the files are the same")
    if any("$" in split_path(file)[1] for file in files):
        raise ValueError("REAPER would replace what follows a $ in the file name")
    for track in {track for tracks in solos for track in tracks}:
        if track._project is not project:
            raise ValueError(f"{track!r} belongs to another project")
        await track.read()  # raises an error when it does not exist
    check_number("start", start, 0.0)
    if end is not None and check_number("end", end, 0.0) <= start:
        raise ValueError(f"end must be after start, not {end}")
    r = project._raw
    for file in files:
        if not overwrite and await r.file_exists(file):
            raise Error(f"{file} already exists")
        await make_directory_of(r, file)

    length, first, last = await project._read(
        lambda r, handle: [
            r.GetProjectLength(handle),
            r.TimeMap2_QNToTime(handle, start),
            r.TimeMap2_QNToTime(handle, end or 0.0),
        ]
    )
    if length <= 0:
        raise Error("there is nothing to render: the project is empty")
    if first >= length:
        raise Error(f"there is nothing to render: the project ends before {start}")
    if end is None:
        last = length + _SECONDS_TO_FADE

    silent = []
    async with apart.start(r, lambda copy: _save_copy(project, copy)) as (other, copy):
        await open_file(other, copy, create=False)
        for key, value in {**_FORMAT, "RENDER_STARTPOS": first, "RENDER_ENDPOS": last}.items():
            await other.GetSetProjectInfo(None, key, value, True)
        await other.GetSetProjectInfo_String(None, "RENDER_FORMAT", _WAV_24_BIT, True)
        tracks = await _tracks(other)
        master = await other.GetMasterTrack(None)
        effects_on = await other.GetMediaTrackInfo_Value(master, "I_FXEN")
        await asyncio.sleep(_SECONDS_TO_PREPARE)
        for file, solo, through in zip(files, solos, through_master):
            await other.SetMediaTrackInfo_Value(master, "I_FXEN", effects_on if through else 0.0)
            if missing := [track for track in solo if track._guid not in tracks]:
                raise Error(f"{missing[0]!r} no longer exists")
            soloed = {track._guid for track in solo}
            for guid, (handle, as_it_was) in tracks.items():
                value = _SOLO_IN_PLACE * (guid in soloed) if solo else as_it_was
                await other.SetMediaTrackInfo_Value(handle, "I_SOLO", value)
            await _render_to(other, file, overwrite)
            if await _is_silent(other, file):
                silent.append(file)
    if silent and not allow_silence:
        raise Error(f"nothing but silence was rendered to {', '.join(silent)}")


async def _save_copy(project: Project, copy: str) -> None:
    await project._read(lambda r, handle: [r.Main_SaveProjectEx(handle, copy, _A_COPY)])
    if not await project._raw.file_exists(copy):
        raise Error(f"REAPER did not write {copy}")


async def _tracks(r: raw.Connection) -> dict[str, tuple[raw.Handle, float]]:
    """The tracks of the project in front by their GUIDs, and how each is soloed."""
    handles = [await r.GetTrack(None, i) for i in range(await r.CountTracks(None))]
    return {
        await r.GetTrackGUID(handle): (handle, await r.GetMediaTrackInfo_Value(handle, "I_SOLO")) for handle in handles
    }


async def _render_to(r: raw.Connection, file: str, overwrite: bool) -> None:
    if await r.file_exists(file):  # REAPER would ask whether to overwrite it, and wait
        if not overwrite:
            raise Error(f"{file} already exists")
        await delete_file(r, file)
    directory, name = split_path(file)
    await r.GetSetProjectInfo_String(None, "RENDER_FILE", directory, True)
    await r.GetSetProjectInfo_String(None, "RENDER_PATTERN", name[: -len(".wav")], True)
    await r.Main_OnCommand(_RENDER_AS_SET_UP, 0)
    if not await r.file_exists(file):
        raise Error(f"REAPER did not write {file}")


async def _is_silent(r: raw.Connection, file: str) -> bool:
    """Whether every sample is 0. REAPER looks, as this program may run on another machine."""
    source = await r.PCM_Source_CreateFromFile(file)
    if source is None:
        raise Error(f"REAPER cannot read {file}, which it rendered")
    # The gain that would bring the peak up to the target, or 1 when no gain does.
    gain = await r.CalculateNormalization(source, _PEAK, _LOUDER_THAN_ANY, 0.0, 0.0)
    await r.PCM_Source_Destroy(source)
    return gain <= 1.0
