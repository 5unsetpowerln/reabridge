"""Reading a project. What changes it is in edit.py."""

from __future__ import annotations

import asyncio
import contextlib
import math
from collections import Counter
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import capnp

from . import raw
from .values import SILENCE, EffectParameter, Error, ItemState, Note, Tempo, TrackState, error_from

if TYPE_CHECKING:
    from .edit import Edit

# How often to start over when the project changes while it is being read or edited.
ATTEMPTS = 5


class _Object:
    """Something in a project. Two are equal when they stand for the same thing in REAPER."""

    def __init__(self, project: Project, handle: raw.Handle | None = None, guid: str | None = None):
        self._project = project
        self._handle = handle  # None until the edit that creates the object is done
        self._guid = guid

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _Object):
            return NotImplemented
        return self is other or (self._guid is not None and self._guid == other._guid and self._project is other._project)

    def __hash__(self) -> int:
        return hash(type(self))  # the GUID of a new object is not known from the beginning

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self._guid or 'not created'}>"

    def _existing(self) -> raw.Handle:
        if self._handle is None:
            raise ValueError(f"{self!r} does not exist: the edit that adds it has not been completed")
        return self._handle


class Track(_Object):
    async def read(self) -> TrackState:
        track = self._existing()

        def record(r: raw.Reaper) -> list[raw.Call]:
            values = [r.GetMediaTrackInfo_Value(track, key) for key in ("D_VOL", "D_PAN", "B_MUTE", "I_SOLO")]
            return [r.GetSetMediaTrackInfo_String(track, "P_NAME", "", False), *values]

        (_, name), volume, pan, muted, soloed = await self._project._read(record)
        return TrackState(name, 20 * math.log10(volume) if volume > 0 else SILENCE, pan, bool(muted), bool(soloed))

    async def items(self) -> list[Item]:
        """The items on the track from first to last. Those holding notes are MidiItems."""
        track = self._existing()
        found = await self._project._read_list(
            lambda r: r.CountTrackMediaItems(track),
            lambda r, i: r.GetTrackMediaItem(track, i),
            lambda r, item: r.GetSetMediaItemInfo_String(item, "GUID", "", False),
        )
        return [
            (MidiItem if await _midi_take(self._project._raw, handle) else Item)(self._project, handle, guid)
            for handle, (_, guid) in found
        ]

    async def effects(self) -> list[Effect]:
        """The effects on the track, in the order the sound passes them."""
        guids = await self._project._effect_guids(self._existing())
        return [Effect(self, guid) for guid in guids]


class Item(_Object):
    async def read(self) -> ItemState:
        item = self._existing()
        r = self._project._raw

        async def read() -> ItemState:
            position, length, muted = await self._project._read(
                lambda r: [r.GetMediaItemInfo_Value(item, key) for key in ("D_POSITION", "D_LENGTH", "B_MUTE")]
            )
            project = self._project._handle
            start, end = await self._project._read(
                lambda r: [r.TimeMap2_timeToQN(project, position), r.TimeMap2_timeToQN(project, position + length)]
            )
            name = ""
            if await r.CountTakes(item):
                _, name = await r.GetSetMediaItemTakeInfo_String(r.GetActiveTake(item), "P_NAME", "", False)
            return ItemState(name, start, end - start, bool(muted))

        return await _translate(read())


class MidiItem(Item):
    async def notes(self) -> list[Note]:
        """The notes of the item, from first to last."""
        return sorted((await read_notes(self)).notes)


class Effect:
    """An effect or instrument on a track."""

    def __init__(self, track: Track, guid: str | None = None):
        self.track = track
        self._guid = guid  # None until the edit that adds the effect is done

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Effect):
            return NotImplemented
        return self is other or (self._guid is not None and self._guid == other._guid and self.track == other.track)

    def __hash__(self) -> int:
        return hash(Effect)

    def __repr__(self) -> str:
        return f"<Effect {self._guid or 'not created'}>"

    async def name(self) -> str:
        track = self.track._existing()
        return (await self._read(lambda r, index: [r.TrackFX_GetFXName(track, index)]))[0][1]

    async def parameters(self) -> list[EffectParameter]:
        """The parameters of the effect. The second one of a name gets " (2)" added, and so on."""
        track = self.track._existing()
        (count,) = await self._read(lambda r, index: [r.TrackFX_GetNumParams(track, index)])

        def record(r: raw.Reaper, index: int) -> list[raw.Call]:
            calls = []
            for i in range(count):
                calls.append(r.TrackFX_GetParamName(track, index, i))
                calls.append(r.TrackFX_GetParamNormalized(track, index, i))
                calls.append(r.TrackFX_GetFormattedParamValue(track, index, i))
            return calls

        answers = iter(await self._read(record))
        seen: Counter[str] = Counter()
        parameters = []
        for (_, name), value, (_, text) in zip(answers, answers, answers):
            seen[name] += 1
            parameters.append(EffectParameter(name if seen[name] == 1 else f"{name} ({seen[name]})", value, text))
        return parameters

    async def _read(self, record: Callable[[raw.Reaper, int], list[raw.Call]]) -> list[Any]:
        """Reads the effect at its index, making sure in the same batch that the index is its own."""
        if self._guid is None:
            raise ValueError(f"{self!r} does not exist: the edit that adds it has not been completed")
        track = self.track._existing()

        async def attempt() -> list[Any]:
            guids = await self.track._project._effect_guids(track)
            if self._guid not in guids:
                raise Error("the effect no longer exists")
            index = guids.index(self._guid)
            batch = await self.track._project._raw.batch()
            (await batch.expect(self._guid)).TrackFX_GetFXGUID(track, index)
            calls = record(batch.attempt, index)
            await batch.run()
            return [await call for call in calls]

        return await _retry(attempt)


class Project:
    """A project open in REAPER."""

    def __init__(self, connection: raw.Connection, handle: raw.Handle):
        self._raw = connection
        self._handle = handle

    def edit(self, name: str) -> Edit:
        """Starts an edit, whose name the user sees in the undo history. Use it with async with."""
        from .edit import Edit

        return Edit(self, name)

    async def tracks(self) -> list[Track]:
        """The tracks from top to bottom, without the master track."""
        found = await self._read_list(
            lambda r: r.CountTracks(self._handle),
            lambda r, i: r.GetTrack(self._handle, i),
            lambda r, track: r.GetTrackGUID(track),
        )
        return [Track(self, handle, guid) for handle, guid in found]

    async def tempo(self) -> Tempo:
        """The tempo and time signature at the start of the project."""
        ((numerator, denominator, bpm),) = await self._read(lambda r: [r.TimeMap_GetTimeSigAtTime(self._handle, 0.0)])
        return Tempo(bpm, numerator, denominator)

    async def undo(self) -> str | None:
        """Undoes the last step of the undo history, whoever made it, and returns its name."""
        return await self._step(lambda r: [r.Undo_CanUndo2(self._handle), r.Undo_DoUndo2(self._handle)])

    async def redo(self) -> str | None:
        """Redoes the step undone last, and returns its name."""
        return await self._step(lambda r: [r.Undo_CanRedo2(self._handle), r.Undo_DoRedo2(self._handle)])

    async def _step(self, record: Callable[[raw.Reaper], list[raw.Call]]) -> str | None:
        name, done = await self._read(record)
        return name if done else None

    async def render(self, path: str) -> None:
        """Renders the whole project through the master track to a new 24-bit WAV file.

        path is an absolute path on the machine REAPER runs on, where no file exists yet.
        When REAPER cannot write there it shows an error, and this waits until someone closes it.
        """
        from .render import render

        await _translate(render(self, path))

    async def _read(self, record: Callable[[raw.Reaper], list[raw.Call]]) -> list[Any]:
        """The answers to the calls record makes, all from the same moment."""

        async def read() -> list[Any]:
            batch = await self._raw.batch()
            calls = record(batch.attempt)
            await batch.run()
            return [await call for call in calls]

        return await _translate(read())

    async def _read_list(
        self,
        count: Callable[[raw.Reaper], raw.Call],
        get: Callable[[raw.Reaper, int], raw.Call],
        identify: Callable[[raw.Reaper, raw.Call], raw.Call],
    ) -> list[tuple[raw.Handle, Any]]:
        """Every object of a list REAPER serves by index, all from the same moment."""

        async def attempt() -> list[tuple[raw.Handle, Any]]:
            expected = await count(self._raw)
            batch = await self._raw.batch()
            counted = count(batch.attempt)
            handles = [get(batch.require, i) for i in range(expected)]
            identities = [identify(batch.attempt, handle) for handle in handles]
            await batch.run()
            if await counted != expected:
                raise _Changed
            return [(await handle, await identity) for handle, identity in zip(handles, identities)]

        return await _retry(attempt)

    async def _effect_guids(self, track: raw.Handle) -> list[str]:
        async def attempt() -> list[str]:
            count = await self._raw.TrackFX_GetCount(track)
            *guids, end = await self._read(lambda r: [r.TrackFX_GetFXGUID(track, i) for i in range(count + 1)])
            if None in guids or end is not None:
                raise _Changed
            return guids

        return await _retry(attempt)


@dataclass
class ItemNotes:
    """The notes of an item as REAPER holds them. notes[i] is the note at index i."""

    take: raw.Handle | raw.Call
    notes: list[Note]
    hash: str | None  # None for an item that does not exist yet
    origin: float  # ticks at the start of the item
    ticks: float  # per quarter note

    def to_ticks(self, position: float) -> float:
        return self.origin + position * self.ticks


async def read_notes(item: MidiItem) -> ItemNotes:
    handle, project = item._existing(), item._project

    async def attempt() -> ItemNotes:
        take = await _midi_take(project._raw, handle)
        if take is None:
            raise Error("the item no longer holds notes")
        position = await project._raw.GetMediaItemInfo_Value(handle, "D_POSITION")
        start = await project._raw.TimeMap2_timeToQN(project._handle, position)
        _, count, _, _ = await project._raw.MIDI_CountEvts(take)

        def record(r: raw.Reaper) -> list[raw.Call]:
            return [
                r.GetMediaItemInfo_Value(handle, "D_POSITION"),
                r.MIDI_CountEvts(take),
                r.MIDI_GetHash(take, True),
                r.MIDI_GetPPQPosFromProjQN(take, start),
                r.MIDI_GetPPQPosFromProjQN(take, start + 1),
                *(r.MIDI_GetNote(take, i) for i in range(count)),
            ]

        same_position, (_, same_count, _, _), (_, hash_), origin, next_, *notes = await project._read(record)
        if same_position != position or same_count != count:
            raise _Changed
        ticks = next_ - origin
        return ItemNotes(
            take,
            [
                # A note REAPER holds may begin before its item, when the item was trimmed.
                _existing_note((begin - origin) / ticks, (end - begin) / ticks, pitch, velocity, channel + 1, muted)
                for _, _, muted, begin, end, channel, pitch, velocity in notes
            ],
            hash_,
            origin,
            ticks,
        )

    return await _retry(attempt)


def _existing_note(start: float, length: float, pitch: int, velocity: int, channel: int, muted: bool) -> Note:
    """A note as it is in REAPER, which may lie where a new one may not."""
    note = object.__new__(Note)
    for name, value in (("start", start), ("length", length), ("pitch", pitch), ("velocity", velocity), ("channel", channel), ("muted", muted)):
        object.__setattr__(note, name, value)
    return note


async def _midi_take(r: raw.Reaper, item: raw.Handle) -> raw.Handle | None:
    if not await r.CountTakes(item):
        return None
    take = await r.GetActiveTake(item)
    return take if take and await r.TakeIsMIDI(take) else None


class _Changed(Exception):
    """The project changed while it was being read."""


async def _retry(attempt: Callable[[], Any]) -> Any:
    for _ in range(ATTEMPTS - 1):
        with contextlib.suppress(_Changed, capnp.KjException):
            return await attempt()
        await asyncio.sleep(0.01)
    try:
        return await _translate(attempt())
    except _Changed:
        raise Error("the project kept changing while it was being read") from None


async def _translate(awaitable: Any) -> Any:
    try:
        return await awaitable
    except capnp.KjException as e:
        raise error_from(e) from None


@contextlib.asynccontextmanager
async def connect(host: str = raw.client.DEFAULT_HOST, port: int = raw.client.DEFAULT_PORT) -> AsyncIterator[Project]:
    """Connects to REAPER, and gives the project whose tab is active at that moment."""
    async with raw.connect(host, port) as connection:
        handle, _ = await connection.EnumProjects(-1)
        yield Project(connection, handle)
