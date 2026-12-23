"""Changing a project."""

from __future__ import annotations

import asyncio
import base64
import bisect
import contextlib
import secrets
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

import capnp

from . import files, raw
from .automation import ENVELOPES, Envelope, Point, check_points, read_envelope, scaled, write_envelope
from .layout import Layout, Place, place_of
from .project import ATTEMPTS, CUSTOM_COLOR, MAX_STATE, STATE_KEYS, TAKEN_BACK, AudioItem, Effect, Item, ItemMidi, MasterTrack, MidiItem, Project, Track, read_midi
from .script import effect_lines, read_script, with_script
from .sends import MAX_CHANNELS, Routing, Send, SendInReaper, read_routing
from .values import (
    FADE_SHAPES,
    SHAPES,
    SILENCE,
    Audio,
    Controller,
    EffectState,
    Error,
    Fade,
    Note,
    Tempo,
    check_color,
    check_integer,
    check_length,
    check_number,
    check_text,
    check_volume,
    error_from,
    is_outdated,
    to_gain,
)

NoteChange = Callable[[list[Note]], Iterable[Note]]
ControllerChange = Callable[[list[Controller]], Iterable[Controller]]
SendChange = Callable[[list[Send]], Iterable[Send]]
PointChange = Callable[[list[Point]], Iterable[Point]]
StateChange = Callable[[EffectState], EffectState]

PATIENCE = 0.5  # seconds an effect that processes sound has to take a state or a parameter
SETTLED = 0.3  # seconds after which a state that did not change again is complete

# Actions of REAPER, all on the selected tracks
FREEZE_TO_STEREO = 41223
FREEZE_TO_MULTICHANNEL = 40877
UNFREEZE = 41644
DUPLICATE_TRACKS = 40062  # of those selected, each right below it and what is in it
DUPLICATE_ITEMS = 41295  # of those selected, right after them, selecting the copies instead


class Edit:
    """Changes to a project that REAPER makes together, as one step of its undo history.

    The methods only note what to do. It is done at the end of the async with block, unless the
    block raises an exception, which discards the edit. When a change fails, all of the edit is
    taken back, and what made it fail is raised: Error when REAPER could not do it, ValueError or
    TypeError when a value turns out not to fit what the project holds.

    An object an edit adds can be given to the other methods of the edit right away, except to
    freeze(), duplicate(), remove(), set_audio() and the place and fades of set_item(), and can be
    read once the edit is done.
    """

    def __init__(self, project: Project, name: str):
        self._project = project
        self._name = check_text("name", name)
        self._changes: list[Callable[[_Recorder], Awaitable[None]]] = []
        self._removals: list[Callable[[_Recorder], Awaitable[None]]] = []
        # The batches after the first, in the same block of the undo history: the changes of what this
        # edit adds, which must be there, and states given to an effect again, which must have taken the
        # one before
        self._later: list[list[Callable[[_Recorder], Awaitable[None]]]] = []
        self._added: set[int] = set()  # ids of the objects this edit adds
        self._removed: list[Track | Item | Effect] = []
        self._parameters_set: list[Effect] = []
        self._placements: list[tuple[Effect, Effect | None]] = []  # where effects go, last in the batch
        self._duplicates: list[tuple[Track | Item, Track | Item, float | None]] = []  # what, its copy, where
        self._states_set: list[Effect] = []
        self._freezes: list[Track] = []
        self._unfreezes: list[Track] = []
        self._state = "new"

    async def __aenter__(self) -> Edit:
        if self._state != "new":
            raise ValueError("an edit can be used only once")
        self._state = "open"
        return self

    async def __aexit__(self, exception_type: Any, *_: Any) -> None:
        self._state = "done"
        if exception_type is not None:
            return
        others = self._changes or self._removals or self._placements
        if (self._freezes or self._unfreezes) and (others or self._duplicates):
            raise ValueError("freeze and unfreeze tracks in an edit that changes nothing else")
        if self._duplicates and others:
            raise ValueError("duplicate tracks and items in an edit that changes nothing else")
        if others or self._freezes or self._unfreezes or self._duplicates:
            # Stopping halfway would leave the undo history of REAPER open, so a canceled edit is completed first.
            commit = asyncio.ensure_future(self._commit())
            try:
                await asyncio.shield(commit)
            except asyncio.CancelledError:
                await asyncio.wait([commit])
                raise

    # Tracks

    def add_track(
        self, name: str, *, before: Track | None = None, after: Track | None = None, into: Track | None = None
    ) -> Track:
        """Adds a track before or after another one, into a folder, or at the bottom.

        The places are those of move_track.
        """
        self._check_open()
        check_text("name", name)
        place = self._place(before, after, into)
        track = Track(self._project)
        self._add(track)

        async def change(r: _Recorder) -> None:
            await r.insert_track(track, place)
            r.require.GetSetMediaTrackInfo_String(r.handle(track), "P_NAME", name, True)

        self._changes.append(change)
        return track

    def move_track(
        self, track: Track, *, before: Track | None = None, after: Track | None = None, into: Track | None = None
    ) -> None:
        """Moves a track, with all that is in it when it is a folder.

        before and after put it above or below another track, in the same folder as that one, and
        below all that is in it when that is a folder. into puts it at the end of a folder, and
        makes a folder of a track that is none yet. A folder is a track like others, and no longer
        one once nothing is in it.

        REAPER moves tracks only in the project in front.
        """
        self._check(track, Track)
        place = self._place(before, after, into)
        if place is None:
            raise ValueError("give one of before, after and into")

        async def change(r: _Recorder) -> None:
            await r.move_track(track, place)

        self._changes.append(change)

    def _place(self, before: Track | None, after: Track | None, into: Track | None) -> Place | None:
        place = place_of(before, after, into)
        if place is not None:
            self._check(place.track, Track)
        return place

    def set_track(
        self,
        track: Track | MasterTrack,
        *,
        name: str | None = None,
        volume_db: float | None = None,
        pan: float | None = None,
        muted: bool | None = None,
        soloed: bool | None = None,
        color: str | None = None,
        polarity_inverted: bool | None = None,
        channels: int | None = None,
        main_send: bool | None = None,
    ) -> None:
        """Changes what is given of a track.

        volume_db goes up to 12, and -inf is silence. color is like "#ff8000", or "default".
        channels is an even number. Without main_send, the track is heard only through its sends.
        The master track takes all but a name, polarity_inverted and main_send.
        """
        self._check(track, (Track, MasterTrack))
        if isinstance(track, MasterTrack) and (name, polarity_inverted, main_send) != (None, None, None):
            raise ValueError("the master track has no name and main_send, and REAPER cannot undo a change of its polarity")
        values: dict[str, float] = {}
        if name is not None:
            check_text("name", name)
        if volume_db is not None:
            values["D_VOL"] = to_gain(check_volume(volume_db))
        if pan is not None:
            values["D_PAN"] = check_number("pan", pan, -1.0, 1.0)
        if muted is not None:
            values["B_MUTE"] = float(bool(muted))
        if soloed is not None:
            values["I_SOLO"] = 2.0 if soloed else 0.0  # 2 is solo in place, what REAPER's button does
        if polarity_inverted is not None:
            values["B_PHASE"] = float(bool(polarity_inverted))
        if channels is not None:
            if check_integer("channels", channels, 2, MAX_CHANNELS) % 2:
                raise ValueError(f"channels must be an even number, not {channels}")
            values["I_NCHAN"] = float(channels)
        if main_send is not None:
            values["B_MAINSEND"] = float(bool(main_send))
        rgb = None if color is None else check_color(color)

        async def change(r: _Recorder) -> None:
            if name is not None:
                r.require.GetSetMediaTrackInfo_String(r.handle(track), "P_NAME", name, True)
            for key, value in values.items():
                r.require.SetMediaTrackInfo_Value(r.handle(track), key, value)
            if channels is not None:
                r.channels[track] = channels
            if main_send is not None:
                r.main_sends[track] = main_send
            if color is not None:
                native = CUSTOM_COLOR | await self._project._raw.ColorToNative(*rgb) if rgb else 0
                r.require.SetMediaTrackInfo_Value(r.handle(track), "I_CUSTOMCOLOR", float(native))

        self._changes.append(change)

    def change_sends(self, track: Track, change: SendChange) -> None:
        """Replaces what a track sends to others by what change returns when given the present sends.

        As with change_notes, change may be called more than once and must depend on its argument
        only. A Send changed with dataclasses.replace keeps what it does not tell, such as its
        automation, unless it goes to another track.

            edit.change_sends(drums, lambda sends: [*sends, Send(reverb, volume_db=-12)])
            edit.change_sends(drums, lambda sends: [replace(s, muted=True) for s in sends])

        The track needs the channels that are taken, which set_track gives it. The one sent to
        gets more when it has too few. Sends that would lead sound back to where it came from are
        refused.
        """
        self._check(track, Track)

        async def apply(r: _Recorder) -> None:
            await r.change_sends(track, change)

        self._changes.append(apply)

    def freeze(self, track: Track) -> None:
        """Replaces what a track plays and its effects by a recording of them, so that they take no CPU.

        Its volume, pan and sends still apply, and can be changed. Freezing a folder or a track
        others send to takes in what it gets from those, which then no longer goes there. The
        recording is a file next to the project. Freezing a frozen track freezes it once more.

        REAPER plays the whole track once for this, which holds up its window, and closes the
        windows of the effects. It freezes tracks only in the project in front, and an edit that
        freezes or unfreezes tracks can change nothing else.
        """
        self._check_freeze(track)
        self._freezes.append(track)

    def unfreeze(self, track: Track) -> None:
        """Brings back the items, effects and sends a track had before it was last frozen.

        They are the same as before, so objects that stood for them can be used again.
        """
        self._check_freeze(track)
        self._unfreezes.append(track)

    def duplicate(self, what: Track | Item, *, start: float | None = None) -> Track | Item:
        """Copies a track right below it, with the tracks in it if it is a folder, or an item to start.

        An item goes right after itself without start. A copy has the items, effects, automation and
        freeze of the original, and is not linked to it. REAPER does this only in the project in
        front, and an edit that duplicates can change nothing else.
        """
        self._check(what, (Track, Item))
        if what._guid is None:
            raise ValueError("duplicate in an edit after the one that adds it")
        if isinstance(what, Track) and start is not None:
            raise ValueError("a track is duplicated right below it")
        if start is not None:
            check_number("start", start, 0.0)
        copy = type(what)(self._project)
        self._add(copy)
        self._duplicates.append((what, copy, start))
        return copy

    def _check_freeze(self, track: Track) -> None:
        self._check(track, Track)
        if track._guid is None:
            raise ValueError("freeze a track in an edit after the one that adds it")
        if track in self._freezes or track in self._unfreezes:
            raise ValueError(f"{track!r} can be frozen or unfrozen only once in an edit")

    # Items

    def add_midi_item(
        self,
        track: Track,
        *,
        start: float,
        length: float,
        notes: Iterable[Note] = (),
        controllers: Iterable[Controller] = (),
        name: str = "",
    ) -> MidiItem:
        """Adds an item to hold notes and controllers, which start at or after its start and end by its end."""
        self._check(track, Track)
        check_number("start", start, 0.0)
        check_length("length", length)
        check_text("name", name)
        initial, bends = list(notes), list(controllers)
        _check_new_notes(initial, length)
        _check_controllers(bends)
        for controller in bends:
            if controller.start > length:
                raise ValueError(f"{controller} is after the end of its item, which is {length} long")
        item = MidiItem(self._project)
        self._add(item)

        async def change(r: _Recorder) -> None:
            handle = r.require.CreateNewMIDIItemInProj(r.handle(track), start, start + length, True)
            r.created(item, handle, r.attempt.GetSetMediaItemInfo_String(handle, "GUID", "", False))
            take = r.require.GetActiveTake(handle)
            if name:
                r.require.GetSetMediaItemTakeInfo_String(take, "P_NAME", name, True)
            r.added_item(item, take, await r.ticks(), initial, bends)

        self._changes.append(change)
        return item

    def add_audio_item(
        self, track: Track, audio: Audio, *, start: float, length: float | None = None, name: str | None = None
    ) -> AudioItem:
        """Adds an item that plays an audio file, which stays where it is.

        Without length it ends where the file does, and it is named after the file unless given a name.

            edit.add_audio_item(track, Audio("/music/crash.wav", start_seconds=2.5, reversed=True), start=60)
        """
        self._check(track, Track)
        audio = replace(audio, path=files.check_path(audio.path))
        check_number("start", start, 0.0)
        if length is not None:
            check_length("length", length)
        called = files.split_path(audio.path)[1] if name is None else check_text("name", name)
        item = AudioItem(self._project)
        self._add(item)

        async def change(r: _Recorder) -> None:
            source, seconds = await r.read_file(audio)
            # Placed like a MIDI item, as only those are by quarter notes, which the edit may move.
            handle = r.require.CreateNewMIDIItemInProj(r.handle(track), start, start + (length or 1), True)
            r.created(item, handle, r.attempt.GetSetMediaItemInfo_String(handle, "GUID", "", False))
            take = r.require.GetActiveTake(handle)
            r.play(track, take, source)
            r.write_take(
                take, {"D_STARTOFFS": source.start, "D_PLAYRATE": audio.rate, "B_PPITCH": audio.keeps_pitch, "D_PITCH": audio.pitch}
            )
            r.require.GetSetMediaItemTakeInfo_String(take, "P_NAME", called, True)
            r.require.SetMediaItemInfo_Value(handle, "D_VOL", to_gain(audio.volume_db))
            if length is None:
                r.require.SetMediaItemInfo_Value(handle, "D_LENGTH", seconds)

        self._changes.append(change)
        return item

    def set_audio(self, item: AudioItem, audio: Audio) -> None:
        """Changes what an item plays, such as `replace(await item.audio(), volume_db=-6)`.

        Its place, length, fades and name stay. An item that loops a part of its file loops the whole
        file once the path, the start or the direction changes.
        """
        self._check(item, AudioItem)
        if id(item) in self._added:
            raise ValueError("give what a new item plays to add_audio_item")

        async def change(r: _Recorder) -> None:
            before = await item.audio()
            after = audio if audio.path == before.path else replace(audio, path=files.check_path(audio.path))
            handle = r.handle(item)
            take = r.require.GetActiveTake(handle)
            (await r.expect(before.path)).GetMediaSourceFileName(r.check.GetMediaItemTake_Source(r.check.GetActiveTake(handle)))
            values = {}
            if (after.path, after.start_seconds, after.reversed) != (before.path, before.start_seconds, before.reversed):
                source, _ = await r.read_file(after)
                r.play(r.attempt.GetMediaItem_Track(handle), take, source)
                values["D_STARTOFFS"] = source.start
            if after.rate != before.rate:
                values["D_PLAYRATE"] = after.rate
            if after.keeps_pitch != before.keeps_pitch:
                values["B_PPITCH"] = after.keeps_pitch
            if after.pitch != before.pitch:
                values["D_PITCH"] = after.pitch
            if after.volume_db != before.volume_db:
                own = await self._project._raw.GetMediaItemTakeInfo_Value(await self._project._raw.GetActiveTake(item._existing()), "D_VOL")
                if not own:
                    values["D_VOL"] = own = 1.0
                r.require.SetMediaItemInfo_Value(handle, "D_VOL", to_gain(after.volume_db) / abs(own))
            r.write_take(take, values)

        self._changes.append(change)

    def set_item(
        self,
        item: Item,
        *,
        name: str | None = None,
        start: float | None = None,
        length: float | None = None,
        muted: bool | None = None,
        fade_in: Fade | None = None,
        fade_out: Fade | None = None,
    ) -> None:
        """Changes what is given of an item. Its notes move with it. Fade() takes a fade away."""
        self._check(item, Item)
        if name is not None:
            check_text("name", name)
        if start is not None:
            check_number("start", start, 0.0)
        if length is not None:
            check_length("length", length)
        for fade in (fade_in, fade_out):
            if fade is not None and not isinstance(fade, Fade):
                raise TypeError(f"{fade!r} is not a Fade")

        async def change(r: _Recorder) -> None:
            handle = r.handle(item)
            if start is not None or length is not None or fade_in is not None or fade_out is not None:
                if item._handle is None:
                    raise ValueError("give the place of a new item to the method that adds it, and its fades in a later edit")
                if r.tempo_set:
                    raise ValueError("move or resize items, or fade them, and set the tempo in separate edits")
                state = await item.read()
                begin = state.start if start is None else start
                end = begin + (state.length if length is None else length)
                fades = (state.fade_in if fade_in is None else fade_in, state.fade_out if fade_out is None else fade_out)
                if fades[0].length + fades[1].length > end - begin + 1e-9:
                    raise ValueError(f"the fades of {item!r} would be longer than it")
                begin_time, end_time, faded_in, fading_out = await self._project._read(
                    lambda r, project: [
                        r.TimeMap2_QNToTime(project, begin),
                        r.TimeMap2_QNToTime(project, end),
                        r.TimeMap2_QNToTime(project, begin + fades[0].length),
                        r.TimeMap2_QNToTime(project, end - fades[1].length),
                    ]
                )
                if start is not None or length is not None:
                    r.require.SetMediaItemInfo_Value(handle, "D_POSITION", begin_time)
                    r.require.SetMediaItemInfo_Value(handle, "D_LENGTH", end_time - begin_time)
                for fading_in, fade, seconds in ((True, fade_in, faded_in - begin_time), (False, fade_out, end_time - fading_out)):
                    if fade is not None:
                        shape, curve = FADE_SHAPES[fade.shape][0 if fading_in else 1]
                        kind = "IN" if fading_in else "OUT"
                        r.require.SetMediaItemInfo_Value(handle, f"D_FADE{kind}LEN", seconds)
                        r.require.SetMediaItemInfo_Value(handle, f"C_FADE{kind}SHAPE", float(shape))
                        r.attempt.SetMediaItemInfo_Value(handle, f"D_FADE{kind}DIR", curve)
            if muted is not None:
                r.require.SetMediaItemInfo_Value(handle, "B_MUTE", float(bool(muted)))
            if name is not None:
                take = r.require.GetActiveTake(handle)
                r.require.GetSetMediaItemTakeInfo_String(take, "P_NAME", name, True)

        self._changes.append(change)

    def change_notes(self, item: MidiItem, change: NoteChange) -> None:
        """Replaces the notes of an item by what change returns when given the present ones.

        change may be called more than once, when the notes are changed elsewhere at that moment,
        so it must depend on its argument only. Controllers and other events are kept.

            edit.change_notes(item, lambda notes: [replace(n, pitch=n.pitch + 12) for n in notes])
        """
        self._check(item, MidiItem)

        async def apply(r: _Recorder) -> None:
            await r.change_notes(item, change)

        self._changes.append(apply)

    def change_controllers(self, item: MidiItem, change: ControllerChange) -> None:
        """Replaces the controllers, pitch bends and pressures of an item by what change returns.

        It is given the present ones, and as with change_notes, may be called more than once and
        must depend on its argument only. Of those at the same moment, the later in the list is the
        one that stays.

            edit.change_controllers(item, lambda _: [
                Controller(0, "pitch bend", -2400, shape="linear"),  # up into the note
                Controller(0.15, "pitch bend", 0),
            ])
        """
        self._check(item, MidiItem)

        async def apply(r: _Recorder) -> None:
            await r.change_controllers(item, change)

        self._changes.append(apply)

    # Effects

    def add_effect(self, track: Track | MasterTrack, name: str, before: Effect | None = None) -> Effect:
        """Adds an effect or instrument to a track's chain, by its name in REAPER, before another or at the end.

        The edit can give it a state, parameters and automation too, which takes effect once it is there.
        """
        self._check(track, (Track, MasterTrack))
        if not check_text("name", name) or name.upper().startswith("FXADD:"):
            raise ValueError(f"{name!r} does not name an effect")
        effect = Effect(track)
        self._check_place(effect, before)
        self._add(effect)

        async def change(r: _Recorder) -> None:
            await r.add_effect(effect, name)

        self._changes.append(change)
        if before is not None:
            self._placements.append((effect, before))
        return effect

    def move_effect(self, effect: Effect, before: Effect | None = None) -> None:
        """Moves an effect before another one of its chain, or to the end. It stays the same effect."""
        self._check(effect, Effect)
        self._check_place(effect, before)
        if effect is before or effect == before:
            raise ValueError(f"{effect!r} cannot be moved before itself")
        self._placements.append((effect, before))

    def _check_place(self, effect: Effect, before: Effect | None) -> None:
        if before is None:
            return
        self._check(before, Effect)
        if before.track != effect.track:
            raise ValueError(f"{before!r} is on another track than {effect!r}")

    def set_parameter(self, effect: Effect, name: str, value: float) -> None:
        """Sets a parameter, by a name Effect.parameters() gives, to a value from 0 to 1.

        Setting several in one edit takes no longer than one: the edit waits about half a second
        until the effects have taken them.
        """
        self._check(effect, Effect)
        check_text("name", name)
        check_number("value", value, 0.0, 1.0)
        self._parameters_set.append(effect)
        self._check_not_both(effect)

        async def change(r: _Recorder) -> None:
            await r.set_parameter(effect, name, value)

        self._changes_of(effect).append(change)

    def set_state(self, effect: Effect, state: EffectState) -> None:
        """Gives an effect all its settings at once, as Effect.state() gave them for the same kind of effect.

        An effect that processes no sound at that moment, such as with the audio device closed, may be
        loaded again for it, which closes its window. A JS effect always is.
        """
        if not isinstance(state, EffectState):
            raise TypeError(f"state must be an EffectState, not {state!r}")
        self._set_state(effect, lambda _: state, depends=False)

    def change_state(self, effect: Effect, change: StateChange) -> None:
        """Replaces the state of an effect by what change returns when given the present one.

        As with change_notes, change may be called more than once and must depend on its argument
        only. REAPER does not check the data, and neither can this package: an effect may ignore
        data it does not understand, or crash. After another set_state or change_state of the same
        effect in this edit, change gets the state the effect holds once it has taken that one, which
        the effect may have changed, such as with what it loaded.
        """
        self._set_state(effect, change, depends=True)

    def _set_state(self, effect: Effect, change: StateChange, depends: bool) -> None:
        self._check(effect, Effect)
        before = self._states_set.count(effect)  # which the effect is to have taken, as it may change them
        self._states_set.append(effect)
        self._check_not_both(effect)

        async def apply(r: _Recorder) -> None:
            await r.change_state(effect, change, depends)

        self._batch_of((1 if id(effect) in self._added else 0) + before).append(apply)

    def _check_not_both(self, effect: Effect) -> None:
        # A state holds the parameters too, and an effect may have other parameters with another state.
        if effect in self._parameters_set and effect in self._states_set:
            raise ValueError("set the parameters and the state of an effect in separate edits")

    # Automation

    def change_automation(self, of: Track | MasterTrack | Effect, name: str, change: PointChange) -> None:
        """Replaces how something moves in time by what change returns when given the present points.

        name is "volume" in dB, "pan" or "muted", 1 or 0, of a track, or a parameter of an effect, from 0 to 1.
        Before the first point its value applies too. Without points, the fader or the parameter applies
        alone again. As with change_notes, change may be called more than once and must depend on its
        argument only.

            edit.change_automation(drums, "volume", lambda _: [Point(96, 0, shape="hold"), Point(100, -inf)])
            edit.change_automation(reverb, "Wet", lambda points: [*points, Point(64, 0.2), Point(72, 0.6)])
        """
        self._check(of, (Track, MasterTrack, Effect))
        if isinstance(of, Effect):
            check_text("name", name)
        elif name not in ENVELOPES:
            raise ValueError(f"the automation of a track is one of {list(ENVELOPES)}, not {name!r}")

        async def apply(r: _Recorder) -> None:
            await r.change_automation(of, name, change)

        self._changes_of(of).append(apply)

    # The project

    def set_tempo(self, tempo: Tempo) -> None:
        """Sets the tempo and time signature at the start of the project."""
        self._check_open()
        if not isinstance(tempo, Tempo):
            raise TypeError(f"tempo must be a Tempo, not {tempo!r}")

        async def change(r: _Recorder) -> None:
            await r.set_tempo(tempo)

        self._changes.append(change)

    def remove(self, what: Track | Item | Effect) -> None:
        """Removes a track with its items and effects, an item or an effect. It cannot be used after this.

        The tracks in a folder that is removed stay, in the folder that one was in.
        """
        self._check(what, (Track, Item, Effect))
        if id(what) in self._added:
            raise ValueError("an edit cannot remove what it adds")
        if any(what in placement for placement in self._placements):
            raise ValueError(f"this edit places effects by {what!r}")
        if any(self._states_set.count(effect) > 1 and what in (effect, effect.track) for effect in self._states_set):
            raise ValueError(f"this edit gives a state more than once to an effect of {what!r}")
        self._removed.append(what)

        async def removal(r: _Recorder) -> None:
            if isinstance(what, Track):
                await r.remove_track(what)
            elif isinstance(what, Item):
                r.require.DeleteTrackMediaItem(r.attempt.GetMediaItem_Track(r.handle(what)), r.handle(what))
            else:
                await r.remove_effect(what)

        # Last, so that the changes before it still find everything where it was.
        self._removals.append(removal)

    # Doing it

    def _add(self, what: Track | Item | Effect) -> None:
        self._added.add(id(what))

    def _changes_of(self, what: Track | MasterTrack | Effect) -> list[Callable[[_Recorder], Awaitable[None]]]:
        return self._batch_of(1 if id(what) in self._added else 0)

    def _batch_of(self, n: int) -> list[Callable[[_Recorder], Awaitable[None]]]:
        """The changes made in the nth batch after the first, which REAPER makes once the one before is done."""
        while len(self._later) < n:
            self._later.append([])
        return self._later[n - 1] if n else self._changes

    def _check_open(self) -> None:
        if self._state != "open":
            raise ValueError("an edit can be changed only inside its async with block")

    def _check(self, what: Any, kind: type | tuple[type, ...]) -> None:
        self._check_open()
        if not isinstance(what, kind):
            raise TypeError(f"{what!r} cannot be used here")
        owner = what.track if isinstance(what, Effect) else what
        if owner._project is not self._project:
            raise ValueError(f"{what!r} belongs to another project")
        if what in self._removed or owner in self._removed:
            raise ValueError(f"this edit removes {what!r}")
        if what._guid is None and id(what) not in self._added:
            raise ValueError(f"{what!r} does not exist: the edit that adds it has not been completed")

    async def _commit(self) -> None:
        batches = [self._changes, *self._later]
        for attempt in range(ATTEMPTS):
            done: list[_Recorder] = []
            guard = None
            mark = f"open-{secrets.token_hex(8)}"
            try:
                if self._later or self._sets_parameters():  # the block stays open between batches
                    guard = await self._guard(mark)
                for n, changes in enumerate(batches):
                    last = n == len(batches) - 1
                    done.append(await self._write(changes, [] if n else self._removals, mark, opens=not n, closes=last))
            except BaseException as e:
                for recorder in reversed(done):
                    await recorder.take_back()
                if isinstance(e, _Conflict):
                    await asyncio.sleep(0.01 * attempt)
                    continue
                if isinstance(e, capnp.KjException):
                    await self._project._show()
                    raise error_from(e) from None
                raise
            finally:
                if guard:
                    guard.release()
            await self._project._show()
            await done[-1].check_freezes()
            return
        raise Error("the project kept changing while it was being edited")

    def _sets_parameters(self) -> bool:
        """Whether write_parameters is to begin the block of the undo history, before the batch of the edit."""
        return any(effect._guid is not None for effect in self._parameters_set)

    async def _guard(self, mark: str) -> raw.Guard:
        """Has the plug-in take the edit back when this program ends, or loses REAPER, with the block open."""
        batch, handle = await self._project._batch()
        (await batch.expect(OPEN)).GetProjExtState(handle, EXTENSION, mark)
        _take_back(batch.attempt, handle, self._name, mark)
        return await batch.guard()

    async def _write(
        self,
        changes: list[Callable[[_Recorder], Awaitable[None]]],
        removals: list[Callable[[_Recorder], Awaitable[None]]],
        mark: str,
        opens: bool = True,
        closes: bool = True,
    ) -> _Recorder:
        """Makes changes in one batch, and in a block of the undo history that may begin before and end after it.

        When this fails, all of the block is undone.
        """
        recorder = _Recorder(self._project, *await self._project._batch(), self._name, mark)
        recorder.begin(opens, closes, parameters=self._sets_parameters())
        try:
            for change in changes:
                await change(recorder)
            await recorder.write_scripts()
            recorder.write_midi()
            await recorder.write_automation()
            await recorder.write_sends()
            await recorder.write_parameters()
            await recorder.write_states()
            for removal in removals:
                await removal(recorder)
            if opens:  # the first batch, which has the changes
                await recorder.write_placements(self._placements)
            recorder.write_folders()
            await recorder.write_duplicates(self._duplicates)
            await recorder.write_freezes(self._freezes, self._unfreezes)
            recorder.write_selection()
            await recorder.run()
        except BaseException:
            await recorder.restore_effects()
            raise
        return recorder


# Where the project holds the marks of the blocks of the undo history that edits have open. REAPER
# keeps them out of the undo history.
EXTENSION = "reabridge"
OPEN = "1"


def _take_back(reaper: raw.Reaper, handle: raw.Call, name: str, mark: str) -> None:
    """Ends the block of the undo history and undoes it."""
    # A block that changed nothing is no step of the history, and undoing would take back what
    # the user did before. The track makes sure that there is a step.
    reaper.InsertTrackInProject(handle, 0, 0)
    reaper.Undo_EndBlock2(handle, name + TAKEN_BACK, -1)
    reaper.Undo_DoUndo2(handle)
    reaper.SetProjExtState(handle, EXTENSION, mark, "")


@dataclass(frozen=True)
class _Source:
    """What a take plays, as REAPER writes it into a project."""

    chunk: str
    start: float  # seconds into it


@dataclass
class _NewMidi:
    item: MidiItem
    before: ItemMidi
    notes: list[Note]
    controllers: list[Controller]


@dataclass
class _NewAutomation:
    of: Track | MasterTrack | Effect
    name: str
    before: Envelope
    points: list[Point]


class _Conflict(Exception):
    """What the edit was prepared from is no longer so. Nothing was changed yet."""


@dataclass
class _NewState:
    effect: Effect
    before: EffectState
    text: str  # what REAPER gives for the state before
    depends: bool  # on the state before
    state: EffectState


@dataclass
class _NewParameters:
    effect: Effect
    values: dict[int, float]  # by their index
    changed: bool = False


class _Recorder:
    """Turns an edit into one batch of calls.

    REAPER finds tracks, effects and notes by index. This follows how the recorded calls shift the
    indices. Before it changes anything, the batch checks that the indices were right to begin with
    and that what the edit uses still exists.
    """

    def __init__(self, project: Project, batch: raw.Batch, handle: raw.Call, name: str, mark: str):
        self._project = project
        self._name = name
        self._mark = mark  # set while the block is open
        self._project_handle = handle
        self._batch = batch
        self.check = batch.check
        self.attempt = batch.attempt
        self.require = batch.require
        self.tempo_set = False
        self._handles: dict[int, raw.Handle | raw.Call] = {}  # of the objects used so far, by id()
        self._created: list[tuple[Any, raw.Call | None, raw.Call]] = []
        self._layout: Layout | None = None
        self._folders_changed = False
        self._selected_before: list[tuple[Track, float]] = []
        self._selected: list[tuple[Track, float]] | None = None  # the same, once this selects others
        self._freeze_counts: dict[Track, float] = {}  # of the tracks to freeze and unfreeze, once that is done
        self.channels: dict[Track, int] = {}  # of tracks, as this edit sets them
        self.main_sends: dict[Track, bool] = {}
        self._routing: list[Routing] | None = None
        self._sends: dict[Track, list[Send]] = {}  # of the tracks whose sends this edit changes
        self._effects: list[tuple[Track, list[Effect]]] = []
        self._midi: list[_NewMidi] = []
        self._automation: list[_NewAutomation] = []
        self._parameters: list[_NewParameters] = []
        self._block_open = False  # before the batch, which has not closed it yet
        self._closes = True
        self._states: list[_NewState] = []
        self._written: list[_NewState] = []
        self._explanations: list[tuple[raw.Call, Exception]] = []

    def begin(self, opens: bool, closes: bool, parameters: bool) -> None:
        """Begins the block of the undo history, unless it is open or write_parameters is to do that."""
        self._block_open = not opens
        self._closes = closes
        if opens and not parameters:
            self._begin_block(self.attempt, self._project_handle)
        self._take_back(self._batch.recovery, self._project_handle)

    def _begin_block(self, reaper: raw.Reaper, handle: raw.Call) -> None:
        reaper.Undo_BeginBlock2(handle)
        reaper.SetProjExtState(handle, EXTENSION, self._mark, OPEN)

    def _take_back(self, reaper: raw.Reaper, handle: raw.Call) -> None:
        _take_back(reaper, handle, self._name, self._mark)

    async def take_back(self) -> None:
        """For when the block was undone after this had run."""
        await self.restore_effects()
        for what, _, _ in self._created:
            what._guid = None
            if not isinstance(what, Effect):
                what._handle = None

    async def run(self) -> None:
        if self._closes:
            self.attempt.Undo_EndBlock2(self._project_handle, self._name, -1)
            self.attempt.SetProjExtState(self._project_handle, EXTENSION, self._mark, "")
        try:
            await self._batch.run()
        except capnp.KjException as e:
            self._block_open = self._block_open and is_outdated(e)  # or its recovery has closed it
            for call, explanation in self._explanations:
                try:
                    await call
                except capnp.KjException as answer:
                    if "REAPER reported a failure" in str(answer):
                        raise explanation from None
            if is_outdated(e):
                raise _Conflict from None
            raise
        self._block_open = False
        for what, handle, guid in self._created:
            if handle is not None:
                what._handle = await handle
            answer = await guid
            what._guid = answer[1] if isinstance(answer, tuple) else answer

    def handle(self, what: Track | Item) -> raw.Handle | raw.Call:
        if id(what) not in self._handles:
            handle = self._handles[id(what)] = what._existing()
            # Any call fails when the object no longer exists.
            if isinstance(what, (Track, MasterTrack)):
                self.check.GetTrackGUID(handle)
            else:
                self.check.CountTakes(handle)
        return self._handles[id(what)]

    def created(self, what: Track | Item, handle: raw.Call, guid: raw.Call) -> None:
        self._handles[id(what)] = handle
        self._created.append((what, handle, guid))

    # Tracks

    async def _tracks(self) -> Layout:
        if self._layout is None:
            tracks = await self._project.tracks()
            handles = [track._existing() for track in tracks]
            answers = await self._project._read(
                lambda r, _: [
                    *(r.GetMediaTrackInfo_Value(handle, "I_FOLDERDEPTH") for handle in handles),
                    *(r.GetMediaTrackInfo_Value(handle, "I_SELECTED") for handle in handles),
                ]
            )
            self._layout = Layout(tracks, [int(depth) for depth in answers[: len(tracks)]])
            self._selected_before = list(zip(tracks, answers[len(tracks) :]))
            inside: list[Track] = []  # the folders around the track
            for i, (track, level) in enumerate(zip(tracks, self._layout.levels)):
                there = self.check.GetTrack(self._project_handle, i)
                (await self._batch.expect(track._guid)).GetTrackGUID(there)
                del inside[level:]
                if inside:
                    (await self._batch.expect(inside[-1]._guid)).GetTrackGUID(self.check.GetParentTrack(there))
                inside.append(track)
        return self._layout

    async def insert_track(self, track: Track, place: Place | None) -> None:
        layout = await self._tracks()
        index = layout.insert(track, place)
        self._folders_changed = True
        self.require.InsertTrackInProject(self._project_handle, index, 0)
        handle = self.require.GetTrack(self._project_handle, index)
        self.created(track, handle, self.attempt.GetTrackGUID(handle))

    async def move_track(self, track: Track, place: Place) -> None:
        layout = await self._tracks()
        before = list(layout.tracks)
        self._write_depths()  # REAPER moves what it takes to be in a folder along with it
        moved, index = layout.move(track, place)
        self._folders_changed = True
        if layout.tracks == before:
            return
        await self._select(moved, before, "moves")
        self.require.ReorderSelectedTracks(index, 0)

    async def _select(self, chosen: list[Track], tracks: list[Track], purpose: str) -> None:
        """Selects the chosen ones of all tracks, until write_selection, for what REAPER does only to selected tracks."""
        if self._selected is None:
            await self._check_in_front(purpose)
            self._selected = self._selected_before
        for each in tracks:
            self.require.SetMediaTrackInfo_Value(self.handle(each), "I_SELECTED", float(each in chosen))

    async def _check_in_front(self, purpose: str) -> None:
        """Makes sure that the project is in front, as REAPER takes the tracks selected there."""
        path = self._project.path
        tab = await files.find_tab(self._project._raw, path) if path else (0, "")
        _, in_front = await self._project._raw.EnumProjects(-1)
        if tab is None or in_front != tab[1]:
            raise Error(f"REAPER {purpose} only in the project in front: have the user bring this one to the front")
        (await self._batch.expect(in_front)).EnumProjects(-1)
        first = self._selected_before[0][0] if self._selected_before else None
        if first:  # projects without a file have the same name
            (await self._batch.expect(first._guid)).GetTrackGUID(self.check.GetTrack(None, 0))
        elif await self._project._raw.CountTracks(None):
            raise Error(f"REAPER {purpose} only in the project in front, which is another one")

    async def remove_track(self, track: Track) -> None:
        (await self._tracks()).remove(track)
        self._folders_changed = True
        self.attempt.DeleteTrack(self.handle(track))

    def write_folders(self) -> None:
        """Puts the folders right, after all that adds, moves and removes tracks."""
        self._write_depths()

    def write_selection(self) -> None:
        """Puts the selection back, after all that selects tracks."""
        if self._selected is not None:
            for track in self._layout.tracks:
                before = next((selected for known, selected in self._selected if known == track), 0.0)
                self.require.SetMediaTrackInfo_Value(self.handle(track), "I_SELECTED", before)

    def _write_depths(self) -> None:
        if self._folders_changed:
            for track, depth in zip(self._layout.tracks, self._layout.depths()):
                self.require.SetMediaTrackInfo_Value(self.handle(track), "I_FOLDERDEPTH", float(depth))
            self._folders_changed = False

    # Freezing

    async def write_freezes(self, freezes: list[Track], unfreezes: list[Track]) -> None:
        """Freezes first, as what is heard on the tracks is known from before the edit."""
        for track in [*freezes, *unfreezes]:
            layout = await self._tracks()
            layout.index(track)
            handle, step = self.handle(track), 1 if track in freezes else -1
            count, channels = await self._project._read(
                lambda r, _: [r.GetMediaTrackInfo_Value(handle, key) for key in ("I_FREEZECOUNT", "I_NCHAN")]
            )
            if step == 1:
                await self._check_heard(track)
            elif not count:
                raise Error(f"{track!r} is not frozen")
            await self._select([track], layout.tracks, "freezes and unfreezes tracks")
            action = UNFREEZE if step == -1 else FREEZE_TO_STEREO if channels <= 2 else FREEZE_TO_MULTICHANNEL
            self.attempt.Main_OnCommandEx(action, 0, self._project_handle)
            self._freeze_counts[track] = count + step

    async def write_duplicates(self, duplicates: list[tuple[Track | Item, Track | Item, float | None]]) -> None:
        """Copies tracks from the last up, so that the others stay where they are, and then items."""
        if not duplicates:
            return
        layout = await self._tracks()
        tracks = sorted(
            ((what, copy) for what, copy, _ in duplicates if isinstance(what, Track)),
            key=lambda pair: layout.index(pair[0]),
            reverse=True,
        )
        for what, _ in tracks:
            index = layout.index(what)
            if any(index < layout.index(other) < layout.end(index) for other, _ in tracks):
                raise ValueError(f"duplicate {what!r} or the tracks in it, not both, in one edit")
        project = self._project_handle
        for what, copy in tracks:
            index = layout.index(what)
            end = layout.end(index)
            await self._select([what], layout.tracks, "duplicates tracks")
            self.attempt.Main_OnCommandEx(DUPLICATE_TRACKS, 0, project)
            handle = self.require.GetTrack(project, end)
            self.created(copy, handle, self.attempt.GetTrackGUID(handle))
            for i in range(end, 2 * end - index):  # REAPER selects the copies
                self.attempt.SetMediaTrackInfo_Value(self.attempt.GetTrack(project, i), "I_SELECTED", 0.0)
        items = [(what, copy, start) for what, copy, start in duplicates if isinstance(what, Item)]
        if items:
            await self._check_in_front("duplicates items")
            selected = await self._project._read_list(
                lambda r, project: r.CountSelectedMediaItems(project),
                lambda r, project, i: r.GetSelectedMediaItem(project, i),
                lambda r, item: r.GetMediaItemInfo_Value(item, "B_UISEL"),
            )
            self.attempt.SelectAllMediaItems(project, False)
            for what, copy, start in items:
                self.require.SetMediaItemInfo_Value(self.handle(what), "B_UISEL", 1.0)
                self.attempt.Main_OnCommandEx(DUPLICATE_ITEMS, 0, project)
                made = self.require.GetSelectedMediaItem(project, 0)
                self.created(copy, made, self.attempt.GetSetMediaItemInfo_String(made, "GUID", "", False))
                if start is not None:
                    length = (await what.read()).length
                    begin, end_time = await self._project._read(
                        lambda r, project: [r.TimeMap2_QNToTime(project, start), r.TimeMap2_QNToTime(project, start + length)]
                    )
                    self.require.SetMediaItemInfo_Value(made, "D_POSITION", begin)
                    self.require.SetMediaItemInfo_Value(made, "D_LENGTH", end_time - begin)
                self.attempt.SelectAllMediaItems(project, False)
            for handle, _ in selected:
                self.attempt.SetMediaItemInfo_Value(handle, "B_UISEL", 1.0)

    async def _check_heard(self, track: Track) -> None:
        """Makes sure that anything is heard on a track, as REAPER otherwise shows an error and waits."""
        layout = await self._tracks()
        mutes = await self._project._read(
            lambda r, _: [r.GetMediaTrackInfo_Value(each._existing(), "B_MUTE") for each in layout.tracks]
        )
        reached = [each for each, muted in zip(layout.tracks, mutes) if muted]
        waiting = [track]
        while waiting:
            passed = waiting.pop()
            if passed in reached:
                continue
            reached.append(passed)
            handle = passed._existing()
            items = await self._project._read_list(
                lambda r, _: r.CountTrackMediaItems(handle),
                lambda r, _, i: r.GetTrackMediaItem(handle, i),
                lambda r, item: r.GetMediaItemInfo_Value(item, "B_MUTE"),
            )
            if not all(muted for _, muted in items):
                return
            for each in layout.tracks:
                routing = await self._routing_of(each)
                if (routing.main_send and layout.folder(each) == passed) or any(
                    send.send.to == passed and not send.send.muted for send in routing.sends
                ):
                    waiting.append(each)
        raise Error(f"{track!r} cannot be frozen: it and what is heard on it have no items, or are muted")

    async def check_freezes(self) -> None:
        """Raises an Error when REAPER did not freeze or unfreeze all, such as when the user canceled it."""
        tracks = list(self._freeze_counts)
        counts = await self._project._read(
            lambda r, _: [r.GetMediaTrackInfo_Value(track._existing(), "I_FREEZECOUNT") for track in tracks]
        ) if tracks else []
        failed = [track for track, count in zip(tracks, counts) if count != self._freeze_counts[track]]
        if failed:
            # When none was done, the edit is no step of the history.
            if len(failed) < len(tracks) and not await self._project._undo_step(self._name):
                raise Error(
                    f"REAPER did not freeze or unfreeze {failed[0]!r}, and the edit could not be taken back, "
                    "as another step came after it"
                )
            raise Error(f"REAPER did not freeze or unfreeze {failed[0]!r}")

    # Sends

    async def _routing_of(self, track: Track) -> Routing:
        if self._routing is None:
            self._routing = await read_routing(self._project)
        for routing in self._routing:
            if routing.track == track:
                return routing
        if track._handle is not None:
            raise Error("the track no longer exists")
        return Routing(track, True, [], [])

    async def change_sends(self, track: Track, change: SendChange) -> None:
        if track not in self._sends:
            routing = await self._routing_of(track)
            for index, name in routing.names:
                (await self._batch.expect(name)).GetTrackSendName(self.handle(track), index)
            self._sends[track] = [each.send for each in routing.sends]
        changed = list(change(list(self._sends[track])))
        for send in changed:
            if not isinstance(send, Send):
                raise TypeError(f"change must return Sends, not {send!r}")
            if not isinstance(send.to, Track):
                raise TypeError(f"a track cannot send to {send.to!r}")
            if send.to._project is not self._project:
                raise ValueError(f"{send.to!r} belongs to another project")
        self._sends[track] = changed

    async def write_sends(self) -> None:
        """Changes, removes and adds sends, after the tracks have got their places.

        REAPER numbers the sends of a track by the places of the tracks they go to.
        """
        for track, sends in self._sends.items():
            layout = await self._tracks()
            handle = self.handle(track)
            before = sorted((await self._routing_of(track)).sends, key=lambda each: layout.index(each.send.to))
            kept: dict[int, Send] = {}  # by the index of the send before
            added = []
            for send in sends:
                old = next((each.send for each in before if each.send._index == send._index), None)
                if old is not None and old.to == send.to and old._index not in kept:
                    kept[old._index] = send
                else:
                    added.append(send)
            for i in reversed(range(len(before))):
                if before[i].send._index not in kept:
                    self.require.RemoveTrackSend(handle, 0, i)
            remaining: list[SendInReaper] = [each for each in before if each.send._index in kept]
            for i, each in enumerate(remaining):
                send = kept[each.send._index]
                if (send.last_from, send.last_to) != (each.send.last_from, each.send.last_to):
                    await self._make_room(track, send)
                for key, value in each.changes_to(send).items():
                    self.require.SetTrackSendInfo_Value(handle, 0, i, key, value)
            places = [layout.index(each.send.to) for each in remaining]
            for send in added:
                await self._check_no_loop(track, send.to)
                await self._make_room(track, send)
                place = layout.index(send.to)
                i = bisect.bisect_right(places, place)
                places.insert(i, place)
                self.require.CreateTrackSend(handle, self.handle(send.to))
                for key, value in send.encode().items():
                    self.require.SetTrackSendInfo_Value(handle, 0, i, key, value)

    async def _channel_count(self, track: Track) -> int:
        if track not in self.channels:
            count = 2.0
            if track._handle is not None:
                (count,) = await self._project._read(lambda r, _: [r.GetMediaTrackInfo_Value(track._handle, "I_NCHAN")])
            self.channels[track] = int(count)
        return self.channels[track]

    async def _make_room(self, track: Track, send: Send) -> None:
        count = await self._channel_count(track)
        if send.last_from > count:
            raise ValueError(f"{send} takes channel {send.last_from}, but the track has {count}: give it more with set_track")
        if send.last_to > await self._channel_count(send.to):
            self.channels[send.to] = send.last_to + send.last_to % 2
            self.require.SetMediaTrackInfo_Value(self.handle(send.to), "I_NCHAN", float(self.channels[send.to]))

    async def _check_no_loop(self, track: Track, to: Track) -> None:
        layout = await self._tracks()
        reached, waiting = [], [to]
        while waiting:
            passed = waiting.pop()
            if passed == track:
                raise ValueError(f"sending from {track!r} to {to!r} would lead its sound back to it")
            if passed in reached:
                continue
            reached.append(passed)
            routing = await self._routing_of(passed)
            waiting += [send.to for send in self._sends.get(passed, [each.send for each in routing.sends])]
            folder = layout.folder(passed)
            if folder is not None and self.main_sends.get(passed, routing.main_send):
                waiting.append(folder)

    # Effects

    async def _chain(self, track: Track | MasterTrack) -> list[Effect]:
        for known, chain in self._effects:
            if known is track or known == track:
                return chain
        chain = []
        if track._handle is not None:
            chain = await track.effects()
            for i, guid in enumerate([*(effect._guid for effect in chain), None]):
                (await self._batch.expect(guid)).TrackFX_GetFXGUID(track._handle, i)
        self._effects.append((track, chain))
        return chain

    async def effect_index(self, effect: Effect) -> int:
        chain = await self._chain(effect.track)
        if effect not in chain:
            raise Error("the effect no longer exists")
        return chain.index(effect)

    async def add_effect(self, effect: Effect, name: str) -> None:
        chain = await self._chain(effect.track)
        track = self.handle(effect.track)
        # From -1000 down, the number is the place to insert at.
        added = self.require.TrackFX_AddByName(track, name, False, -1000 - len(chain))
        self._explanations.append((added, Error(f"REAPER has no effect named {name!r}")))
        self._created.append((effect, None, self.attempt.TrackFX_GetFXGUID(track, len(chain))))
        chain.append(effect)

    async def write_placements(self, placements: list[tuple[Effect, Effect | None]]) -> None:
        """Moves effects to their places, after all else, which finds them where they were."""
        for effect, before in placements:
            index, chain = await self.effect_index(effect), await self._chain(effect.track)
            if before is not None and before not in chain:
                raise Error(f"{before!r}, to place {effect!r} before, no longer exists")
            place = len(chain) - 1 if before is None else chain.index(before)
            if before is not None and index < place:
                place -= 1  # the effect leaves its place first
            if place != index:
                handle = self.handle(effect.track)
                self.require.TrackFX_CopyToTrack(handle, index, handle, place, True)
                chain.insert(place, chain.pop(index))

    async def remove_effect(self, effect: Effect) -> None:
        index = await self.effect_index(effect)
        self.require.TrackFX_Delete(self.handle(effect.track), index)
        (await self._chain(effect.track)).pop(index)

    async def set_parameter(self, effect: Effect, name: str, value: float) -> None:
        parameters = await effect.parameters()
        names = [parameter.name for parameter in parameters]
        index = effect._find_parameter(names, name)
        await self.effect_index(effect)
        new = next((known for known in self._parameters if known.effect == effect), None)
        if new is None:
            new = _NewParameters(effect, {})
            self._parameters.append(new)
        new.values[index] = value
        new.changed = any(parameters[i].value != v for i, v in new.values.items())

    async def write_parameters(self) -> None:
        """Begins the block of the undo history and sets the parameters, before the batch runs.

        Many effects take them only when they next process sound, and some a little later still.
        REAPER would then keep the state from before as what this step of the undo history led to:
        undoing would go back too far, and redoing would not bring the new values back. So this
        waits until the states of the effects have changed. The block stays open meanwhile, since
        REAPER makes a step of its own when a parameter changes outside of one.
        """
        if not self._parameters:
            return
        async with self._project._processing_sound():
            batch, handle = await self._project._batch()
            if not self._block_open:
                self._begin_block(batch.attempt, handle)
                self._take_back(batch.recovery, handle)
            waits = []
            for new in self._parameters:
                with contextlib.suppress(Error):  # it may give no state
                    state, text = await new.effect._read_state()
                    if new.changed and not state.is_script:  # those take everything at once
                        waits.append((new.effect, text))
                track, index = await self._find_for(batch, new.effect)
                for parameter, value in new.values.items():
                    batch.require.TrackFX_SetParamNormalized(track, index, parameter, value)
            await self._run_now(batch)
            self._block_open = True
            await asyncio.gather(*(self._settle(*wait) for wait in waits))

    async def _settle(self, effect: Effect, before: str) -> None:
        """Waits until the state has changed and stays so. It may not hold what was set, such as REAPER's own "Wet"."""
        loop = asyncio.get_running_loop()
        start = changed = loop.time()
        text = before
        while loop.time() < (start + PATIENCE if text == before else min(changed + SETTLED, start + 4 * PATIENCE)):
            await asyncio.sleep(0.01)
            _, now = await effect._read_state()
            if now != text:
                text, changed = now, loop.time()

    async def change_state(self, effect: Effect, change: StateChange, depends: bool) -> None:
        new = next((known for known in self._states if known.effect == effect), None)
        if new is None:
            state, text = await effect._read_state()
            new = _NewState(effect, state, text, depends, state)
            self._states.append(new)
        changed = change(new.state)
        if not isinstance(changed, EffectState):
            raise TypeError(f"change must return an EffectState, not {changed!r}")
        if changed.effect != new.state.effect:
            raise ValueError(f"{changed!r} cannot be given to {new.state.effect!r}")
        new.state = changed

    async def write_scripts(self) -> None:
        """Gives JS effects their states, in the batch and before it looks for the automation of the effects.

        REAPER takes such a state only in the text of a track, and giving a track that loads all its
        effects again. So another track gets the effect alone, which then moves to where the old one was.
        It keeps its GUID, its automation and all else the text tells.
        """
        r = self._project._raw
        for new in self._states:
            if not new.state.is_script or (new.state == new.before and not new.depends):
                continue
            index, track = await self.effect_index(new.effect), new.effect.track._existing()
            (_, text), (_, again) = await asyncio.gather(*(r.GetTrackStateChunk(track, False) for _ in range(2)))
            lines = effect_lines(text, new.effect._guid)
            if new.depends:
                if read_script(lines) != new.text:
                    raise _Conflict
                if text == again:  # else another effect of the track never gives the same text twice
                    (await self._batch.expect(text)).GetTrackStateChunk(track, False)
                if new.state == new.before:
                    continue
            effect = "\n".join(with_script(lines, new.state.data.decode()))
            self.require.InsertTrackInProject(self._project_handle, 0, 0)
            passing = self.require.GetTrack(self._project_handle, 0)
            self.require.SetTrackStateChunk(passing, f"<TRACK\n<FXCHAIN\n{effect}\n>\n>", False)
            self.require.TrackFX_GetFXName(passing, 0)  # fails when REAPER has not loaded it
            handle = self.handle(new.effect.track)
            self.require.TrackFX_Delete(handle, index)
            self.require.TrackFX_CopyToTrack(passing, 0, handle, index, True)
            self.require.DeleteTrack(passing)

    async def write_states(self) -> None:
        """Gives the effects their states, before the batch runs.

        An effect may take a state only when it next processes sound, and until then give the old
        one. REAPER would then keep the old one as what this step of the undo history led to, and
        redoing the step would bring that back. So this waits until the effects have taken them.
        An effect that processes no sound is loaded again instead, since an effect that has not
        processed any yet takes a state at once. REAPER makes that a step of the undo history, so
        it is a part of the batch.
        """
        for new in self._states:
            if new.state.is_script:
                continue
            index, key = await self.effect_index(new.effect), _state_key(new.state)
            track = self.handle(new.effect.track)
            if new.depends and new.state == new.before:
                (await self._batch.expect(new.text)).TrackFX_GetNamedConfigParm(track, index, key)
                continue
            text = base64.b64encode(new.state.data).decode()
            if len(text) >= MAX_STATE:
                raise ValueError(f"{new.state!r} is too large")
            self._written.append(new)
            await self._write_state(new, text, new.text if new.depends else None)
            if text != new.text and not await self._is_taken(new):
                self.attempt.TrackFX_SetOffline(track, index, True)
                self.attempt.TrackFX_SetOffline(track, index, False)
                self.require.TrackFX_SetNamedConfigParm(track, index, key, text)

    async def restore_effects(self) -> None:
        """Takes back what write_parameters and write_states did outside the batch."""
        if self._block_open:
            with contextlib.suppress(capnp.KjException, Error):
                batch, handle = await self._project._batch()
                self._take_back(batch.attempt, handle)
                await batch.run()
        for new in self._written:
            with contextlib.suppress(capnp.KjException, Error, _Conflict):  # the first problem is the one to tell
                await self._write_state(new, new.text, None)

    async def _write_state(self, new: _NewState, text: str, expected: str | None) -> None:
        batch, _ = await self._project._batch()
        track, index = await self._find_for(batch, new.effect)
        key = _state_key(new.state)
        if expected is not None:
            (await batch.expect(expected)).TrackFX_GetNamedConfigParm(track, index, key)
        batch.require.TrackFX_SetNamedConfigParm(track, index, key, text)
        try:
            await self._run_now(batch)
        except capnp.KjException as e:
            if "REAPER reported a failure" in str(e):
                raise Error(f"{new.state.effect!r} refused the state") from None
            raise

    async def _find_for(self, batch: raw.Batch, effect: Effect) -> tuple[raw.Handle, int]:
        """The track and index of an effect, for another batch than the one of the edit, which fails if it has moved."""
        track, index = effect.track._existing(), await self.effect_index(effect)
        (await batch.expect(effect._guid)).TrackFX_GetFXGUID(track, index)
        return track, index

    async def _run_now(self, batch: raw.Batch) -> None:
        try:
            await batch.run()
        except capnp.KjException as e:
            if is_outdated(e):
                raise _Conflict from None
            raise

    async def _is_taken(self, new: _NewState) -> bool:
        loop = asyncio.get_running_loop()
        end = loop.time() + PATIENCE
        while (await new.effect._read_state())[1] == new.text:
            if loop.time() > end or not await self._project._raw.Audio_IsRunning():
                return False
            await asyncio.sleep(0.01)
        return True

    # Notes

    async def read_file(self, audio: Audio) -> tuple[_Source, float]:
        """What an item has to play for audio, and the seconds that lasts."""
        r = self._project._raw
        found = await r.PCM_Source_CreateFromFileEx(audio.path, True)
        length, _ = await r.GetMediaSourceLength(found) if found else (0.0, False)
        if not length:  # REAPER opens a file that is missing too
            raise Error(f"REAPER cannot read sound from {audio.path}")
        if audio.start_seconds > length or (audio.start_seconds == length and not audio.reversed):
            raise Error(f"{audio.path} ends after {length} seconds, so an item cannot begin at {audio.start_seconds}")
        quote = next((q for q in "\"'`" if q not in audio.path), None)
        if quote is None:
            raise Error(f"REAPER cannot keep a path with every kind of quote: {audio.path}")
        chunk = f"<SOURCE {await r.GetMediaSourceType(found)}\nFILE {quote}{audio.path}{quote}\n>"
        if not audio.reversed:
            return _Source(chunk, audio.start_seconds), (length - audio.start_seconds) / audio.rate
        # REAPER plays only a section backwards, from its end.
        section = f"<SOURCE SECTION\nLENGTH {audio.start_seconds!r}\nMODE 2\nSTARTPOS 0\nOVERLAP 0.01\n{chunk}\n>"
        return _Source(section, 0.0), audio.start_seconds / audio.rate

    def play(self, track: Track | raw.Call, take: raw.Call, source: _Source) -> None:
        """Gives a take another source, by way of an item that has it and goes away again.

        Only the text of an item can describe a reversed source, and it would replace all of the item.
        """
        handle = self.handle(track) if isinstance(track, Track) else track
        passing = self.require.AddMediaItemToTrack(handle)
        self.require.SetItemStateChunk(passing, f"<ITEM\nPOSITION 0\nLENGTH 1\n{source.chunk}\n>", False)
        self.require.SetMediaItemTake_Source(
            take, self.require.GetMediaItemTake_Source(self.require.GetActiveTake(passing))
        )
        self.require.DeleteTrackMediaItem(handle, passing)

    def write_take(self, take: raw.Call, values: dict[str, float]) -> None:
        for key, value in values.items():
            self.require.SetMediaItemTakeInfo_Value(take, key, float(value))

    async def expect(self, text: str) -> raw.Reaper:
        return await self._batch.expect(text)

    async def ticks(self) -> float:
        known, value = await self._project._raw.get_config_var_string("miditicksperbeat")
        return float(value) if known else 960.0

    def added_item(
        self, item: MidiItem, take: raw.Call, ticks: float, notes: list[Note], controllers: list[Controller]
    ) -> None:
        self._midi.append(_NewMidi(item, ItemMidi(take, [], [], None, 0.0, ticks), notes, controllers))

    async def _midi_of(self, item: MidiItem) -> _NewMidi:
        for known in self._midi:
            if known.item is item or known.item == item:
                return known
        before = await read_midi(item)
        (await self._batch.expect(before.hash)).MIDI_GetHash(before.take, False)
        new = _NewMidi(item, before, before.notes, [each for _, each in before.controllers if each])
        self._midi.append(new)
        return new

    async def change_notes(self, item: MidiItem, change: NoteChange) -> None:
        new = await self._midi_of(item)
        changed = list(change(sorted(new.notes)))
        for note in changed:
            if not isinstance(note, Note):
                raise TypeError(f"change must return Notes, not {note!r}")
        new.notes = changed

    async def change_controllers(self, item: MidiItem, change: ControllerChange) -> None:
        new = await self._midi_of(item)
        changed = list(change(sorted(new.controllers, key=lambda each: each.start)))
        _check_controllers(changed)
        new.controllers = changed

    def write_midi(self) -> None:
        for new in self._midi:
            self._write_notes(new.before, new.notes)
            self._write_controllers(new.before, new.controllers)
            self.attempt.MIDI_Sort(new.before.take)

    def _write_notes(self, before: ItemMidi, notes: list[Note]) -> None:
        """Deletes and inserts only the notes that differ, so that the others stay untouched."""
        missing = Counter(notes)
        obsolete = []
        for index, note in enumerate(before.notes):
            if missing[note]:
                missing[note] -= 1
            else:
                obsolete.append(index)
        for index in reversed(obsolete):
            self.require.MIDI_DeleteNote(before.take, index)
        for note in sorted(missing.elements()):
            self.require.MIDI_InsertNote(
                before.take,
                False,
                note.muted,
                before.to_ticks(note.start),
                before.to_ticks(note.start + note.length),
                note.channel - 1,
                note.pitch,
                note.velocity,
                True,  # sorted later
            )

    def _write_controllers(self, before: ItemMidi, controllers: list[Controller]) -> None:
        """Deletes and inserts those of the moments at which any differ.

        REAPER puts a new one after all at the same moment or before it, which tells its index.
        """
        wanted: dict[float, list[Controller]] = {}
        for controller in controllers:
            wanted.setdefault(float(round(before.to_ticks(controller.start))), []).append(controller)
        present: dict[float, list[Controller]] = {}
        for place, controller in before.controllers:
            if controller:
                present.setdefault(place, []).append(controller)
        changed = {place for place in wanted.keys() | present.keys() if wanted.get(place) != present.get(place)}
        places = [place for place, _ in before.controllers]
        for index in reversed(range(len(places))):
            if places[index] in changed and before.controllers[index][1]:
                self.require.MIDI_DeleteCC(before.take, index)
                del places[index]
        for place in sorted(changed):
            for new in wanted.get(place, []):
                index = bisect.bisect_right(places, place)
                places.insert(index, place)
                message, *data = new.encode()
                self.require.MIDI_InsertCC(before.take, False, new.muted, place, message, new.channel - 1, *data)
                self.require.MIDI_SetCCShape(before.take, index, SHAPES[new.shape][1], new.tension, True)

    # Automation

    async def change_automation(self, of: Track | MasterTrack | Effect, name: str, change: PointChange) -> None:
        new = next((known for known in self._automation if known.of == of and known.name == name), None)
        if new is None:
            before = await read_envelope(of, name)
            if isinstance(of, Effect):
                await self.effect_index(of)
            else:
                self.handle(of)
            if before.chunk is not None:
                (await self._batch.expect(before.chunk)).GetEnvelopeStateChunk(before.get(self.check, False), False)
            new = _NewAutomation(of, name, before, before.points)
            self._automation.append(new)
        changed = list(change(list(new.points)))
        check_points(changed, "parameter" if isinstance(of, Effect) else name)
        new.points = sorted(changed, key=lambda point: point.position)

    async def write_automation(self) -> None:
        for new in self._automation:
            if new.points and self.tempo_set:
                raise ValueError("change automation and set the tempo in separate edits")
            if new.points == new.before.points and new.before.active == bool(new.points):
                continue
            times = await self._project._read(
                lambda r, project: [r.TimeMap2_QNToTime(project, point.position) for point in new.points]
            )
            values = await scaled(
                self._project, new.before.scaling, [new.before.to_raw(point.value) for point in new.points]
            )
            write_envelope(self._batch, new.before, list(zip(times, values, new.points)))

    # The project

    async def set_tempo(self, tempo: Tempo) -> None:
        self.tempo_set = True
        ((exists, time, *_),) = await self._project._read(lambda r, project: [r.GetTempoTimeSigMarker(project, 0)])
        at_start = 0 if exists and time <= 0.0 else -1  # -1 adds a marker
        self.require.SetTempoTimeSigMarker(
            self._project_handle, at_start, 0.0, -1, -1.0, tempo.bpm, tempo.numerator, tempo.denominator, False
        )


def _state_key(state: EffectState) -> str:
    return STATE_KEYS[state.effect.startswith("CLAP")]


def _check_new_notes(notes: list[Note], length: float) -> None:
    for note in notes:
        if not isinstance(note, Note):
            raise TypeError(f"notes must be Notes, not {note!r}")
        if note.start + note.length > length + 1e-9:
            raise ValueError(f"{note} ends after its item, which is {length} long")


def _check_controllers(controllers: list[Controller]) -> None:
    for controller in controllers:
        if not isinstance(controller, Controller):
            raise TypeError(f"controllers must be Controllers, not {controller!r}")
