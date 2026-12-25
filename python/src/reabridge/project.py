"""Reading a project. What changes it is in edit.py."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import os
from collections import Counter
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import capnp

from . import files, raw
from .apart import start as start_apart
from .automation import Point, read_envelope
from .script import effect_lines, read_script
from .sends import Send, read_routing
from .values import (
    FADE_SHAPES,
    SHAPES,
    Audio,
    Controller,
    EffectParameter,
    EffectState,
    Error,
    Fade,
    ItemState,
    Note,
    Tempo,
    TrackState,
    Transport,
    check_number,
    check_text,
    error_from,
    is_outdated,
    to_db,
)

if TYPE_CHECKING:
    from .edit import Edit
    from .render import Solo

# How often to start over when the project changes while it is being read or edited.
ATTEMPTS = 5

# What REAPER calls the states of effects: those of VST, and those of CLAP ones.
STATE_KEYS = ("vst_chunk", "clap_chunk")
SOUND = 0.2  # seconds of sound processing in which effects take their states
# Added to the name of an edit that failed, whose step REAPER keeps to redo, as nothing can drop it.
TAKEN_BACK = " (failed and taken back)"
CUSTOM_COLOR = 0x1000000
_PLAYING, _PAUSED, _RECORDING = 1, 2, 4  # of GetPlayStateEx  # set in the color of a track that has one of its own
MAX_STATE = 64 * 1024 * 1024 - 1  # characters the plug-in has room for

# Makes calls in a batch, given the project it is for.
Record = Callable[[raw.Reaper, raw.Call], list[raw.Call]]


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


class _AnyTrack(_Object):
    async def read(self) -> TrackState:
        track = self._existing()

        def record(r: raw.Reaper, _: raw.Call) -> list[raw.Call]:
            values = [
                r.GetMediaTrackInfo_Value(track, key)
                for key in ("D_VOL", "D_PAN", "B_MUTE", "I_SOLO", "I_CUSTOMCOLOR", "B_PHASE", "I_NCHAN", "B_MAINSEND", "I_FREEZECOUNT")
            ]
            return [r.GetSetMediaTrackInfo_String(track, "P_NAME", "", False), *values]

        (_, name), volume, pan, muted, soloed, color, *rest = await self._project._read(record)
        inverted, channels, main_send, freezes = rest
        shown = "default"
        if int(color) & CUSTOM_COLOR:
            native = self._project._raw.ColorFromNative(int(color) & (CUSTOM_COLOR - 1))
            shown = "#%02x%02x%02x" % tuple(await _translate(native))
        return TrackState(
            name, to_db(volume), pan, bool(muted), bool(soloed), shown, bool(inverted), int(channels), bool(main_send), bool(freezes)
        )

    async def effects(self) -> list[Effect]:
        """The effects on the track, in the order the sound passes them."""
        guids = await self._project._effect_guids(self._existing())
        return [Effect(self, guid) for guid in guids]

    async def automation(self, name: str) -> list[Point]:
        """How the "volume" in dB, the "pan" or "muted", 1 or 0, moves in time, from the first point to the last.

        The volume adds to the one of the fader. Points are given also when the user has bypassed
        them. Those in automation items are not among them.
        """
        return (await read_envelope(self, name)).points


class MasterTrack(_AnyTrack):
    """The track all others go through. It is always there, and cannot be moved or removed."""


class Track(_AnyTrack):
    async def folder(self) -> Track | None:
        """The track whose folder this one is in, or None. A track is a folder when others are in it."""
        track = self._existing()

        async def read() -> Track | None:
            (parent,) = await self._project._read(lambda r, _: [r.GetParentTrack(track)])
            return Track(self._project, parent, await self._project._raw.GetTrackGUID(parent)) if parent else None

        return await _translate(read())

    async def sends(self) -> list[Send]:
        """What the track sends to others, in the order of those. Hardware outputs are not among them."""
        self._existing()
        for routing in await read_routing(self._project):
            if routing.track == self:
                return [each.send for each in routing.sends]
        raise Error("the track no longer exists")

    async def items(self) -> list[Item]:
        """The items on the track from first to last.

        Those holding notes are MidiItems, and those playing a file are AudioItems.
        """
        track = self._existing()
        found = await self._project._read_list(
            lambda r, _: r.CountTrackMediaItems(track),
            lambda r, _, i: r.GetTrackMediaItem(track, i),
            lambda r, item: r.GetSetMediaItemInfo_String(item, "GUID", "", False),
        )
        kinds = [await _translate(_item_type(self._project._raw, handle)) for handle, _ in found]
        return [kind(self._project, handle, guid) for kind, (handle, (_, guid)) in zip(kinds, found)]


class Item(_Object):
    async def read(self) -> ItemState:
        item = self._existing()
        r = self._project._raw

        async def read() -> ItemState:
            position, length, muted, *fades = await self._project._read(
                lambda r, _: [r.GetMediaItemInfo_Value(item, key) for key in ("D_POSITION", "D_LENGTH", "B_MUTE", *_FADE_KEYS)]
            )
            fade_in, fade_out = fades[0:3], fades[3:6]
            start, end, faded_in, fading_out = await self._project._read(
                lambda r, project: [
                    r.TimeMap2_timeToQN(project, position),
                    r.TimeMap2_timeToQN(project, position + length),
                    r.TimeMap2_timeToQN(project, position + fade_in[0]),
                    r.TimeMap2_timeToQN(project, position + length - fade_out[0]),
                ]
            )
            name = ""
            if await r.CountTakes(item):
                _, name = await r.GetSetMediaItemTakeInfo_String(r.GetActiveTake(item), "P_NAME", "", False)
            return ItemState(
                name,
                start,
                end - start,
                bool(muted),
                _fade(faded_in - start, *fade_in[1:], fading_in=True),
                _fade(end - fading_out, *fade_out[1:], fading_in=False),
            )

        return await _translate(read())


# Of an item, for fading in and then out: the length in seconds, the shape and the curve.
_FADE_KEYS = ("D_FADEINLEN", "C_FADEINSHAPE", "D_FADEINDIR", "D_FADEOUTLEN", "C_FADEOUTSHAPE", "D_FADEOUTDIR")


def _fade(length: float, shape: float, curve: float, fading_in: bool) -> Fade:
    if length <= 1e-9:
        return Fade()
    for name, pairs in FADE_SHAPES.items():
        held_shape, held_curve = pairs[0 if fading_in else 1]
        if held_shape == shape and abs(held_curve - curve) < 1e-6:
            return Fade(length, name)
    return _existing(Fade, length=length, shape=None)


class MidiItem(Item):
    async def notes(self) -> list[Note]:
        """The notes of the item, from first to last."""
        return sorted((await read_midi(self)).notes)

    async def controllers(self) -> list[Controller]:
        """The values of controllers, pitch bend and pressure in the item, from first to last."""
        return [controller for _, controller in (await read_midi(self)).controllers if controller]


class AudioItem(Item):
    async def audio(self) -> Audio:
        """The file the item plays, and how."""
        item = self._existing()
        r = self._project._raw

        async def read() -> Audio:
            take = await _audio_take(r, item)
            if take is None:
                raise Error("the item no longer plays a file")

            def record(r: raw.Reaper, _: raw.Call) -> list[raw.Call]:
                source = r.GetMediaItemTake_Source(take)
                return [
                    r.GetMediaSourceFileName(source),
                    r.PCM_Source_GetSectionInfo(source),
                    r.GetMediaItemInfo_Value(item, "D_VOL"),
                    *(r.GetMediaItemTakeInfo_Value(take, key) for key in ("D_VOL", "D_STARTOFFS", "D_PLAYRATE", "B_PPITCH", "D_PITCH")),
                ]

            path, section, item_volume, take_volume, start, rate, keeps_pitch, pitch = await self._project._read(record)
            # A looped or reversed part of a file is a source of its own, and start is counted in it.
            is_section, section_start, section_length, backwards = section
            if is_section:
                start = section_start + (section_length - start if backwards else start)
            return _existing(
                Audio,
                path=path,
                start_seconds=start,
                rate=rate,
                reversed=is_section and backwards,
                volume_db=to_db(item_volume * take_volume),
                keeps_pitch=bool(keeps_pitch),
                pitch=pitch,
            )

        return await _translate(read())


class Effect:
    """An effect or instrument on a track."""

    def __init__(self, track: Track | MasterTrack, guid: str | None = None):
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

        async def attempt() -> list[Any]:
            (count,) = await self._read(lambda r, index: [r.TrackFX_GetNumParams(track, index)])

            def record(r: raw.Reaper, index: int) -> list[raw.Call]:
                calls = [r.TrackFX_GetNumParams(track, index)]  # counted again with the values
                for i in range(count):
                    calls.append(r.TrackFX_GetParamName(track, index, i))
                    calls.append(r.TrackFX_GetParamNormalized(track, index, i))
                    calls.append(r.TrackFX_GetFormattedParamValue(track, index, i))
                return calls

            counted, *values = await self._read(record)
            if counted != count:
                raise _Changed
            return values

        answers = iter(await _retry(attempt))
        seen: Counter[str] = Counter()
        parameters = []
        for (_, name), value, (_, text) in zip(answers, answers, answers):
            seen[name] += 1
            parameters.append(EffectParameter(name if seen[name] == 1 else f"{name} ({seen[name]})", value, text))
        return parameters

    @staticmethod
    def _find_parameter(names: list[str], name: str) -> int:
        if names.count(name) != 1:
            problem = "no parameter" if name not in names else "more than one parameter"
            raise ValueError(f"the effect has {problem} named {name!r}; it has {names}")
        return names.index(name)

    async def automation(self, name: str) -> list[Point]:
        """How a parameter moves in time, from 0 to 1, as Track.automation() gives it."""
        return (await read_envelope(self, name)).points

    async def show(self) -> None:
        """Opens the window of the effect, floating, on the desktop of the REAPER that holds it.

        That is in sight for the REAPER in use, and out of sight for a REAPER apart on Windows.
        """
        track = self.track._existing()
        await self._read(lambda r, index: [r.TrackFX_Show(track, index, 3)])

    async def hide(self) -> None:
        """Closes the floating window of the effect."""
        track = self.track._existing()
        await self._read(lambda r, index: [r.TrackFX_Show(track, index, 2)])

    async def shown(self) -> bool:
        """Whether the window of the effect is open, floating or in the window of its chain."""
        track = self.track._existing()
        (opened,) = await self._read(lambda r, index: [r.TrackFX_GetOpen(track, index)])
        return bool(opened)

    async def state(self) -> EffectState:
        """All settings of the effect, which VST, CLAP and JS effects give, though not all of them do."""
        return (await self._read_state())[0]

    async def _read_state(self) -> tuple[EffectState, str]:
        """The state, and the text REAPER gives for it."""
        track = self.track._existing()
        (_, name), (_, kind), *texts = await self._read(
            lambda r, index: [
                r.TrackFX_GetNamedConfigParm(track, index, key) for key in ("fx_name", "fx_type", *STATE_KEYS)
            ]
        )
        if kind == "JS":
            ((_, text),) = await self._read(lambda r, _: [r.GetTrackStateChunk(track, False)])
            state = read_script(effect_lines(text, self._guid))
            return EffectState(name, state.encode()), state
        text = next((text for known, text in texts if known and text), None)
        if text is None:
            raise Error(f"{name!r} does not give its state, or one too large to read")
        if len(text) >= MAX_STATE:
            raise Error(f"the state of {name!r} is too large to read")
        return EffectState(name, base64.b64decode(text)), text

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
            batch, _ = await self.track._project._batch()
            (await batch.expect(self._guid)).TrackFX_GetFXGUID(track, index)
            calls = record(batch.attempt, index)
            await batch.run()
            return [await call for call in calls]

        return await _retry(attempt)


class Project:
    """A project open in REAPER.

    It stands for the project's file, whichever tab that is open in or in front, and using it once
    the file is closed is an error.
    """

    def __init__(self, connection: raw.Connection, path: str | None, unsaved: raw.Handle | None = None):
        self._raw = connection
        self._path = path
        self._unsaved = unsaved  # the project itself, while there is no path to know it by

    @property
    def path(self) -> str | None:
        """Where the project is saved, or None before it has been saved for the first time."""
        return self._path

    async def save(self, path: str | os.PathLike[str] | None = None) -> None:
        """Saves the project to its file.

        With a path, saves it to that new file instead, which is the project's file from then on.
        It is an absolute path that ends in .rpp on the machine REAPER runs on, and missing
        directories are made. When REAPER cannot write the file it shows an error, and this waits
        until someone closes it.
        """
        if path is None and self._path is None:
            raise ValueError("the project has no file yet: give a path to save it to")
        target = self._path if path is None else files.check_path(path, ".rpp")
        await _translate(files.save(self, target))
        renamed = target != self._path
        self._path, self._unsaved = target, None
        if renamed:  # what waits to be shown waits for the name before
            await self._show()

    def edit(self, name: str) -> Edit:
        """Starts an edit, whose name the user sees in the undo history. Use it with async with."""
        from .edit import Edit

        return Edit(self, name)

    async def tracks(self) -> list[Track]:
        """The tracks from top to bottom, without the master track."""
        found = await self._read_list(
            lambda r, project: r.CountTracks(project),
            lambda r, project, i: r.GetTrack(project, i),
            lambda r, track: r.GetTrackGUID(track),
        )
        return [Track(self, handle, guid) for handle, guid in found]

    async def transport(self) -> Transport:
        """Whether the project plays, is paused or records, where it plays, and the edit cursor."""
        state, playing_at, cursor = await self._read(
            lambda r, handle: [r.GetPlayStateEx(handle), r.GetPlayPositionEx(handle), r.GetCursorPositionEx(handle)]
        )
        moving = bool(state & (_PLAYING | _PAUSED))
        position, cursor = await self._read(
            lambda r, handle: [r.TimeMap2_timeToQN(handle, playing_at if moving else cursor), r.TimeMap2_timeToQN(handle, cursor)]
        )
        return Transport(bool(state & _PLAYING), bool(state & _PAUSED), bool(state & _RECORDING), position, cursor)

    async def play(self, start: float | None = None) -> None:
        """Starts playing the project from the edit cursor. A project that plays already goes on as it is.

        With start, a position in quarter notes, the edit cursor moves there first, and a project that plays already
        plays on from there. Raises Error when REAPER does not play then, such as when its audio device does not run.
        """
        if start is not None:
            check_number("start", start, 0)
            (seconds,) = await self._read(lambda r, handle: [r.TimeMap2_QNToTime(handle, start)])
            await self._read(lambda r, handle: [r.SetEditCurPos2(handle, seconds, False, True)])  # and seek playback
        (state,) = await self._read(lambda r, handle: [r.GetPlayStateEx(handle)])
        if state & _PLAYING:
            return
        _, state = await self._read(lambda r, handle: [r.OnPlayButtonEx(handle), r.GetPlayStateEx(handle)])
        if not state & _PLAYING:
            raise Error("REAPER did not start playing the project: its audio device may not run")

    async def stop(self) -> None:
        """Stops the project, whether it plays, is paused or records."""
        await self._read(lambda r, handle: [r.OnStopButtonEx(handle)])

    async def length(self) -> float:
        """Where the project ends, in quarter notes: at the end of its last item, marker or region, or 0."""
        (seconds,) = await self._read(lambda r, handle: [r.GetProjectLength(handle)])
        (position,) = await self._read(lambda r, handle: [r.TimeMap2_timeToQN(handle, seconds)])
        return position

    @contextlib.asynccontextmanager
    async def apart(self) -> AsyncIterator[Project]:
        """A copy of the project as it is now, with what is not saved, in another REAPER started for the block as
        connect(apart=True) starts one, which ends with the block without saving.

        What is done in the copy does not change the project, which keeps its file, its undo history and whether it
        is saved.
        """
        async with start_apart(self._raw, self._save_copy) as (other, copy):
            await _translate(files.open_file(other, copy, False))
            yield Project(other, copy)

    async def launch(self, command: str) -> None:
        """Starts a command line on the machine REAPER runs on, and returns without waiting for it to end.

        The program starts on the desktop of the REAPER connected to, so one that a REAPER apart on Windows starts is
        out of sight with it and can reach its windows. Whether the program could be started is not told.
        """
        if not check_text("command", command).strip():
            raise ValueError("a command line cannot be empty")
        await self._read(lambda r, handle: [r.ExecProcess(command, -2)])  # -2: not waited for, minimized on Windows

    async def master(self) -> MasterTrack:
        """The master track."""

        async def read() -> MasterTrack:
            batch, project = await self._batch()
            track = batch.require.GetMasterTrack(project)
            guid = batch.attempt.GetTrackGUID(track)
            await batch.run()
            return MasterTrack(self, await track, await guid)

        return await _retry(read)

    async def tempo(self) -> Tempo:
        """The tempo and time signature at the start of the project."""
        ((numerator, denominator, bpm),) = await self._read(lambda r, project: [r.TimeMap_GetTimeSigAtTime(project, 0.0)])
        return Tempo(bpm, numerator, denominator)

    async def undo(self) -> str | None:
        """Undoes the last step of the undo history, whoever made it, and returns its name."""
        return await self._step(lambda r, project: [r.Undo_CanUndo2(project), r.Undo_DoUndo2(project)])

    async def redo(self) -> str | None:
        """Redoes the step undone last, and returns its name.

        The step of an edit that failed, which REAPER keeps to redo, is refused with Error.
        """
        for _ in range(ATTEMPTS):
            (name,) = await self._read(lambda r, project: [r.Undo_CanRedo2(project)])
            if name is None:
                return None
            if name.endswith(TAKEN_BACK):
                raise Error(f"the step to redo is that of {name[: -len(TAKEN_BACK)]!r}, which failed and was taken back")
            if await self._step_if(name, redo=True):
                return name
        raise Error("the undo history kept changing")

    async def _step(self, record: Record) -> str | None:
        name, done = await self._read(record)
        if done:
            await self._show()
            await _translate(self._let_effects_take_states())
        return name if done else None

    async def _undo_step(self, name: str) -> bool:
        """Undoes the last step of the undo history only when it has this name, and tells whether it did."""
        return await self._step_if(name)

    async def _step_if(self, name: str, redo: bool = False) -> bool:
        """Undoes, or redoes, the step next to the present one only when it has this name, and tells whether it did."""

        async def undo() -> bool:
            batch, project = await self._batch()
            expected = await batch.expect(name)
            (expected.Undo_CanRedo2 if redo else expected.Undo_CanUndo2)(project)
            (batch.attempt.Undo_DoRedo2 if redo else batch.attempt.Undo_DoUndo2)(project)
            try:
                await batch.run()
            except capnp.KjException as e:
                if is_outdated(e):
                    return False
                raise
            return True

        if not await _translate(undo()):
            return False
        await self._show()
        await _translate(self._let_effects_take_states())
        return True

    async def _let_effects_take_states(self) -> None:
        """Effects that take a state only when they process sound take what they were given."""
        async with self._processing_sound() as opened:
            if opened:
                await asyncio.sleep(SOUND)

    @contextlib.asynccontextmanager
    async def _processing_sound(self) -> AsyncIterator[bool]:
        """Lets effects process sound in the block, which is told whether they did not before.

        REAPER closes the audio device while it is in the background, if so set. Without a device
        there is nothing to do.
        """
        opened = False
        if not await self._raw.Audio_IsRunning():
            await self._raw.Audio_Init()
            opened = await self._raw.Audio_IsRunning()
        try:
            yield opened
        finally:
            if opened and not await self._raw.GetPlayState():
                await self._raw.Audio_Quit()

    async def render(
        self,
        output: str | os.PathLike[str] | Solo,
        *more: str | os.PathLike[str] | Solo,
        start: float = 0.0,
        end: float | None = None,
        overwrite: bool = False,
        allow_silence: bool = False,
    ) -> None:
        """Renders the project through the master track to new 24-bit WAV files.

        An output is an absolute path on the machine REAPER runs on, or a Solo, which has the path
        and the tracks to hear alone. Where a file exists already, this raises Error unless
        overwrite is set. With more outputs, they are rendered one after the other. The effects are
        loaded only once, which makes this faster than a call for each, and instruments that play
        several versions of a hit in turn, such as MODO DRUM, go on with the next version, while
        the first file is the same whenever it is rendered.

        start and end are positions in quarter notes. Without an end, a second is added after the
        end of the project, its last item, marker or region, for the sound to fade out; with one, the file ends right there. A note held over
        the start is played from there, and the echoes of what was before it are missing.

        When every sample of a file is 0, this raises Error once all are rendered, and leaves the
        files. When rendering fails, the files rendered before stay, and a file to overwrite may be
        gone already. Set allow_silence where silence may be right.

        Another REAPER is started to render a copy of the project as it is now, so the one in use
        can be worked with meanwhile, and the project changed. When the other one cannot write
        there it shows an error, and this waits until someone closes it, or on Windows, where
        the error is out of sight, raises it after a minute.
        """
        from .render import render

        await _translate(render(self, [output, *more], start, end, overwrite, allow_silence))

    async def _save_copy(self, copy: str) -> None:
        """Saves the project as it is now into the file copy, and leaves it with its own file."""
        await self._read(lambda r, handle: [r.Main_SaveProjectEx(handle, copy, 0)])  # 0: no track template
        if not await self._raw.file_exists(copy):
            raise Error(f"REAPER did not write {copy}")

    async def _batch(self) -> tuple[raw.Batch, raw.Call]:
        """A batch, and the project to use in it.

        A tab may get another file, and a file another tab, at any time. So the batch takes the
        project from the tab that is to hold the file, and does nothing when it holds another.
        """
        if self._path is None:
            batch = await self._raw.batch()
            (await batch.expect("")).GetProjectName(self._unsaved)
            return batch, self._unsaved
        tab = await files.find_tab(self._raw, self._path)
        if tab is None:
            raise Error(f"{self._path} is no longer open in REAPER")
        index, name = tab
        batch = await self._raw.batch()
        return batch, (await batch.expect(name)).EnumProjects(index)

    async def _show(self) -> None:
        await _translate(self._defer_layout())

    async def _defer_layout(self) -> None:
        """Has REAPER show what was changed, once the project is in front.

        REAPER works out where the items are drawn only for the project in front. Those added to
        another stay out of sight until it is asked to.
        """
        if self._path is None:
            project, name = self._unsaved, ""
        else:
            tab = await files.find_tab(self._raw, self._path)
            if tab is None:
                return
            project, name = await self._raw.EnumProjects(tab[0])
            if name != tab[1]:  # the tabs changed just now
                return await self._defer_layout()
        first = await self._raw.GetTrack(project, 0)
        batch = await self._raw.batch()
        batch.check.CountTracks(project)  # fails once the project is closed
        (await batch.expect(name)).EnumProjects(-1)
        if not name and first:  # all projects without a file have the same name
            (await batch.expect(await self._raw.GetTrackGUID(first))).GetTrackGUID(batch.check.GetTrack(None, 0))
        batch.attempt.TrackList_AdjustWindows(False)
        batch.attempt.UpdateArrange()
        await batch.defer()

    async def _read(self, record: Record) -> list[Any]:
        """The answers to the calls record makes, all from the same moment."""

        async def read() -> list[Any]:
            for _ in range(ATTEMPTS):
                batch, project = await self._batch()
                calls = record(batch.attempt, project)
                try:
                    await batch.run()
                except capnp.KjException as e:
                    if not is_outdated(e):
                        raise
                else:
                    return [await call for call in calls]
            raise Error("the project is not the one it was, or its tabs kept changing")

        return await _translate(read())

    async def _read_list(
        self,
        count: Callable[[raw.Reaper, raw.Call], raw.Call],
        get: Callable[[raw.Reaper, raw.Call, int], raw.Call],
        identify: Callable[[raw.Reaper, raw.Call], raw.Call],
    ) -> list[tuple[raw.Handle, Any]]:
        """Every object of a list REAPER serves by index, all from the same moment."""

        async def attempt() -> list[tuple[raw.Handle, Any]]:
            (expected,) = await self._read(lambda r, project: [count(r, project)])
            batch, project = await self._batch()
            counted = count(batch.attempt, project)
            handles = [get(batch.require, project, i) for i in range(expected)]
            identities = [identify(batch.attempt, handle) for handle in handles]
            await batch.run()
            if await counted != expected:
                raise _Changed
            return [(await handle, await identity) for handle, identity in zip(handles, identities)]

        return await _retry(attempt)

    async def _effect_guids(self, track: raw.Handle) -> list[str]:
        async def attempt() -> list[str]:
            count = await self._raw.TrackFX_GetCount(track)
            *guids, end = await self._read(lambda r, _: [r.TrackFX_GetFXGUID(track, i) for i in range(count + 1)])
            if None in guids or end is not None:
                raise _Changed
            return guids

        return await _retry(attempt)


@dataclass
class ItemMidi:
    """What is in an item as REAPER holds it. notes[i] is the note at index i."""

    take: raw.Handle | raw.Call
    notes: list[Note]
    controllers: list[tuple[float, Controller | None]]  # with their ticks, and None for other events among them
    hash: str | None  # None for an item that does not exist yet
    origin: float  # ticks at the start of the item
    ticks: float  # per quarter note

    def to_ticks(self, position: float) -> float:
        return self.origin + position * self.ticks


async def read_midi(item: MidiItem) -> ItemMidi:
    handle, project = item._existing(), item._project

    async def attempt() -> ItemMidi:
        take = await _midi_take(project._raw, handle)
        if take is None:
            raise Error("the item no longer holds notes")
        position = await project._raw.GetMediaItemInfo_Value(handle, "D_POSITION")
        (start,) = await project._read(lambda r, project: [r.TimeMap2_timeToQN(project, position)])
        (second,) = await project._read(lambda r, project: [r.TimeMap2_QNToTime(project, start + 1)])
        _, count, others, _ = await project._raw.MIDI_CountEvts(take)

        def record(r: raw.Reaper, project: raw.Call) -> list[raw.Call]:
            return [
                r.GetMediaItemInfo_Value(handle, "D_POSITION"),
                r.TimeMap2_QNToTime(project, start + 1),
                r.MIDI_CountEvts(take),
                r.MIDI_GetHash(take, False),
                # Through seconds, since MIDI_GetPPQPosFromProjQN takes the tempo of the project in front.
                r.MIDI_GetPPQPosFromProjTime(take, position),
                r.MIDI_GetPPQPosFromProjTime(take, second),
                *(r.MIDI_GetNote(take, i) for i in range(count)),
                *(r.MIDI_GetCC(take, i) for i in range(others)),
                *(r.MIDI_GetCCShape(take, i) for i in range(others)),
            ]

        same_position, same_second, (_, *counts, _), (_, hash_), origin, next_, *events = await project._read(record)
        if same_position != position or same_second != second or counts != [count, others]:
            raise _Changed
        origin, next_ = round(origin, 6), round(next_, 6)  # seconds do not hold a quarter note exactly
        ticks = next_ - origin
        notes, messages, shapes = events[:count], events[count : count + others], events[count + others :]
        return ItemMidi(
            take,
            [
                # A note REAPER holds may begin before its item, when the item was trimmed.
                _existing(
                    Note,
                    start=(begin - origin) / ticks,
                    length=(end - begin) / ticks,
                    pitch=pitch,
                    velocity=velocity,
                    channel=channel + 1,
                    muted=muted,
                )
                for _, _, muted, begin, end, channel, pitch, velocity in notes
            ],
            [
                (place, _controller((place - origin) / ticks, muted, message, channel + 1, first, second, shape, tension))
                for (_, _, muted, place, message, channel, first, second), (_, shape, tension) in zip(messages, shapes)
            ],
            hash_,
            origin,
            ticks,
        )

    return await _retry(attempt)


def _existing(kind: type, /, **values: Any) -> Any:
    """A value as it is in REAPER, which may lie where a new one may not."""
    made = object.__new__(kind)
    for name, value in values.items():
        object.__setattr__(made, name, value)
    return made


def _controller(
    start: float, muted: bool, message: int, channel: int, first: int, second: int, shape: int, tension: float
) -> Controller | None:
    what = {
        0xB0: {"kind": first, "value": second},
        0xD0: {"kind": "pressure", "value": first},
        0xE0: {"kind": "pitch bend", "value": (second << 7 | first) - 8192},
    }.get(message)
    if what is None:
        return None
    name = next((name for name, (_, number) in SHAPES.items() if number == shape), "hold")
    bend = tension if name == "bezier" else 0.0
    return _existing(Controller, start=start, **what, channel=channel, shape=name, tension=bend, muted=muted)


async def _midi_take(r: raw.Reaper, item: raw.Handle) -> raw.Handle | None:
    if not await r.CountTakes(item):
        return None
    take = await r.GetActiveTake(item)
    return take if take and await r.TakeIsMIDI(take) else None


async def _audio_take(r: raw.Reaper, item: raw.Handle) -> raw.Handle | None:
    if not await r.CountTakes(item):
        return None
    take = await r.GetActiveTake(item)
    if not take or await r.TakeIsMIDI(take):
        return None
    source = await r.GetMediaItemTake_Source(take)
    return take if source and await r.GetMediaSourceFileName(source) else None


async def _item_type(r: raw.Reaper, item: raw.Handle) -> type[Item]:
    if await _midi_take(r, item):
        return MidiItem
    return AudioItem if await _audio_take(r, item) else Item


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
async def connect(
    path: str | os.PathLike[str] | None = None,
    *,
    create: bool = False,
    apart: bool = False,
    host: str = raw.client.DEFAULT_HOST,
    port: int = raw.client.DEFAULT_PORT,
) -> AsyncIterator[Project]:
    """Connects to REAPER, and gives the project saved at path.

    path is an absolute path that ends in .rpp on the machine REAPER runs on. The project is opened
    in a new tab unless it is open already. With create, a file that does not exist is made, along
    with its directory. When the file is not a project REAPER shows an error, and this waits until
    someone closes it.

    Without path, gives the project whose tab is in front at that moment.

    With apart, another REAPER is started for it, with the same effects, and ends with the connection,
    without saving. The one in use is then safe from effects that crash, and its user from waiting.
    Without path it gives a new project. The other REAPER has an audio device without sound, and
    no MIDI devices or control surfaces. Its plug-in listens on a port between 20000 and 31999, which a firewall must
    let through when REAPER runs on another machine, as for Project.render(). On Windows the other
    REAPER stays out of sight, and when one of its windows waits for an answer, it ends after a
    minute, and an Error tells what the window says.
    """
    if path is not None:
        path = files.check_path(path, ".rpp")
    elif create:
        raise ValueError("give the path of the project to create")
    async with contextlib.AsyncExitStack() as stack:
        connection = await stack.enter_async_context(raw.connect(host, port))
        if apart:
            connection, _ = await stack.enter_async_context(start_apart(connection))
        if path is None:
            handle, name = await connection.EnumProjects(-1)
            yield Project(connection, name or None, handle)
        else:
            await _translate(files.open_file(connection, path, create))
            yield Project(connection, path)
