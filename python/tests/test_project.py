"""Tests of the high-level library against a running REAPER (`mise run test` starts one)."""

import asyncio
import itertools
import math
import os
import struct
import sys
import wave
from dataclasses import replace

import capnp
import pytest

import reabridge
from reabridge import Audio, AudioItem, Controller, Effect, EffectState, Error, Fade, MidiItem, Note, Point, Send, Solo, Tempo

HOST = os.environ.get("REABRIDGE_HOST", reabridge.raw.client.DEFAULT_HOST)
PORT = int(os.environ.get("REABRIDGE_PORT", reabridge.raw.client.DEFAULT_PORT))
MELODY = [Note(0, 1, 60), Note(1, 1, 64, velocity=80), Note(2, 2, 67, channel=2, muted=True)]


def run(test):
    """Runs test(project) on a project without tracks or tempo markers."""

    async def main():
        async with reabridge.connect(host=HOST, port=PORT) as project:
            r = project._raw
            await r.Undo_BeginBlock2(None)  # undoing the first step of a test must not undo this
            for i in reversed(range(await r.CountTracks(None))):
                await r.DeleteTrack(r.GetTrack(None, i))
            for i in reversed(range(await r.CountTempoTimeSigMarkers(None))):
                await r.DeleteTempoTimeSigMarker(None, i)
            await r.SetCurrentBPM(None, 120.0, False)
            await r.Undo_EndBlock2(None, "prepare a test", -1)
            return await test(project)

    return asyncio.run(main())


async def add_melody(project):
    async with project.edit("add a melody") as edit:
        track = edit.add_track("melody")
        item = edit.add_midi_item(track, start=4, length=8, notes=MELODY, name="phrase")
    return track, item


async def names(project):
    return [(await track.read()).name for track in await project.tracks()]


async def tree(project):
    """The names of the tracks, each after those of the folders it is in."""
    paths = []
    for track in await project.tracks():
        path = [(await track.read()).name]
        while track := await track.folder():
            path.insert(0, (await track.read()).name)
        paths.append("/".join(path))
    return paths


async def add_folders(project):
    """Adds a, F with b and c in it, d and e."""
    async with project.edit("add folders") as edit:
        tracks = {name: edit.add_track(name) for name in "aFde"}
        for name in "bc":
            tracks[name] = edit.add_track(name, into=tracks["F"])
    assert await tree(project) == ["a", "F", "F/b", "F/c", "d", "e"]
    return tracks


def close(a, b):
    return len(a) == len(b) and all(
        math.isclose(x.start, y.start, abs_tol=1e-6)
        and math.isclose(x.length, y.length, abs_tol=1e-6)
        and (x.pitch, x.velocity, x.channel, x.muted) == (y.pitch, y.velocity, y.channel, y.muted)
        for x, y in zip(a, b)
    )


def test_an_edit_is_one_step_of_the_undo_history():
    async def test(project):
        track, item = await add_melody(project)
        assert await project.tracks() == [track]
        assert await track.items() == [item] and isinstance((await track.items())[0], MidiItem)
        state = await item.read()
        assert (state.name, state.start, state.length) == ("phrase", pytest.approx(4), pytest.approx(8))
        assert close(await item.notes(), MELODY)

        assert await project.undo() == "add a melody"
        assert await project.tracks() == []
        with pytest.raises(Error, match="no longer exists"):
            await track.read()
        assert await project.redo() == "add a melody"
        assert close(await item.notes(), MELODY)

    run(test)


def test_changes_a_track():
    async def test(project):
        track, _ = await add_melody(project)
        async with project.edit("mix") as edit:
            edit.set_track(track, name="lead", volume_db=-6, pan=-0.5, soloed=True)
        state = await track.read()
        assert (state.name, state.soloed, state.muted) == ("lead", True, False)
        assert (state.volume_db, state.pan) == (pytest.approx(-6), pytest.approx(-0.5))
        assert (state.color, state.polarity_inverted) == ("default", False)
        assert (state.channels, state.main_send) == (2, True)
        async with project.edit("route") as edit:
            edit.set_track(track, channels=6, main_send=False)
        state = await track.read()
        assert (state.channels, state.main_send) == (6, False)
        async with project.edit("mark") as edit:
            edit.set_track(track, color="#FF8001", polarity_inverted=True)
        state = await track.read()
        assert (state.name, state.color, state.polarity_inverted) == ("lead", "#ff8001", True)
        async with project.edit("unmark") as edit:
            edit.set_track(track, color="default", polarity_inverted=False)
        state = await track.read()
        assert (state.color, state.polarity_inverted) == ("default", False)
        async with project.edit("silence") as edit:
            edit.set_track(track, volume_db=-math.inf, soloed=False, muted=True)
        state = await track.read()
        assert (state.name, state.volume_db, state.muted, state.soloed) == ("lead", -math.inf, True, False)

    run(test)


def test_places_and_removes_tracks():
    async def test(project):
        async with project.edit("add") as edit:
            a = edit.add_track("a")
            edit.add_track("c")
            b = edit.add_track("b", after=a)
            edit.add_track("b2", after=b)
        assert await names(project) == ["a", "b", "b2", "c"]
        async with project.edit("rearrange") as edit:
            edit.remove(a)
            edit.add_track("after a", after=b)
            with pytest.raises(ValueError, match="removes"):
                edit.set_track(a, name="gone")
        assert await names(project) == ["b", "after a", "b2", "c"]

    run(test)


@pytest.mark.parametrize(
    "track, place, expected",
    [
        ("d", {"before": "b"}, ["a", "F", "F/d", "F/b", "F/c", "e"]),
        ("d", {"after": "b"}, ["a", "F", "F/b", "F/d", "F/c", "e"]),
        ("e", {"into": "F"}, ["a", "F", "F/b", "F/c", "F/e", "d"]),
        ("d", {"into": "F"}, ["a", "F", "F/b", "F/c", "F/d", "e"]),  # stays where it is
        ("c", {"after": "F"}, ["a", "F", "F/b", "c", "d", "e"]),  # this too
        ("b", {"after": "F"}, ["a", "F", "F/c", "b", "d", "e"]),
        ("b", {"before": "a"}, ["b", "a", "F", "F/c", "d", "e"]),
        ("F", {"after": "e"}, ["a", "d", "e", "F", "F/b", "F/c"]),
        ("F", {"before": "a"}, ["F", "F/b", "F/c", "a", "d", "e"]),
        ("F", {"into": "d"}, ["a", "d", "d/F", "d/F/b", "d/F/c", "e"]),
        ("a", {"into": "c"}, ["F", "F/b", "F/c", "F/c/a", "d", "e"]),
        ("a", {"after": "F"}, ["F", "F/b", "F/c", "a", "d", "e"]),
    ],
)
def test_moves_tracks_and_folders(track, place, expected):
    async def test(project):
        tracks = await add_folders(project)
        r = project._raw
        await r.SetOnlyTrackSelected(tracks["e"]._handle)
        async with project.edit("move") as edit:
            edit.move_track(tracks[track], **{side: tracks[other] for side, other in place.items()})
        assert await tree(project) == expected
        selected = [await r.GetMediaTrackInfo_Value(t._handle, "I_SELECTED") for t in tracks.values()]
        assert selected == [float(name == "e") for name in tracks]
        assert await project.undo() == "move"
        assert await tree(project) == ["a", "F", "F/b", "F/c", "d", "e"]
        assert await project.redo() == "move"
        assert await tree(project) == expected

    run(test)


def test_changes_folders_many_times_in_one_edit():
    async def test(project):
        tracks = await add_folders(project)
        async with project.edit("rearrange") as edit:
            edit.move_track(tracks["c"], after=tracks["F"])
            x = edit.add_track("x", into=tracks["F"])
            edit.move_track(tracks["F"], after=tracks["e"])
            edit.move_track(x, into=tracks["d"])
            edit.move_track(tracks["F"], into=x)
            edit.add_track("y", before=tracks["F"])
            edit.remove(tracks["a"])
        assert await tree(project) == ["c", "d", "d/x", "d/x/y", "d/x/F", "d/x/F/b", "e"]
        assert await project.undo() == "rearrange"
        assert await tree(project) == ["a", "F", "F/b", "F/c", "d", "e"]
        assert await project.undo() == "add folders"
        assert await project.tracks() == []

    run(test)


def test_removing_tracks_keeps_the_folders():
    async def test(project):
        tracks = await add_folders(project)
        async with project.edit("remove the last of a folder") as edit:
            edit.remove(tracks["c"])
        assert await tree(project) == ["a", "F", "F/b", "d", "e"]
        await project.undo()
        async with project.edit("remove a folder") as edit:
            edit.remove(tracks["F"])
        assert await tree(project) == ["a", "b", "c", "d", "e"]
        assert await project.undo() == "remove a folder"
        # What REAPER's own functions may leave: an end without a folder.
        await project._raw.DeleteTrack(tracks["F"]._handle)
        async with project.edit("add") as edit:
            edit.add_track("f")
        assert await tree(project) == ["a", "b", "c", "d", "e", "f"]

    run(test)


def test_rejects_places_that_make_no_sense():
    async def test(project):
        tracks = await add_folders(project)
        async with project.edit("bad") as edit:
            with pytest.raises(ValueError, match="give one"):
                edit.move_track(tracks["a"])
            with pytest.raises(ValueError, match="only one"):
                edit.move_track(tracks["a"], before=tracks["b"], into=tracks["F"])
        for other in "Fb":
            with pytest.raises(ValueError, match="itself"):
                async with project.edit("into itself") as edit:
                    edit.move_track(tracks["F"], into=tracks[other])
        assert await tree(project) == ["a", "F", "F/b", "F/c", "d", "e"]
        assert await project.undo() == "add folders"

    run(test)


def test_moves_tracks_only_in_front(tmp_path, at_reaper):
    async def main():
        async with connect(at_reaper(tmp_path / "back.rpp"), create=True) as back:
            async with back.edit("add") as edit:
                a, b = edit.add_track("a"), edit.add_track("b")
            async with connect(at_reaper(tmp_path / "front.rpp"), create=True) as front:
                async with front.edit("add") as edit:
                    x = edit.add_track("x")
                    edit.add_track("y")
                with pytest.raises(Error, match="in front"):
                    async with back.edit("move") as edit:
                        edit.move_track(b, before=a)
                assert await names(back) == ["a", "b"]
                async with back.edit("add an item") as edit:
                    edit.add_midi_item(a, start=0, length=1)
                with pytest.raises(Error, match="in front"):
                    async with back.edit("freeze") as edit:
                        edit.freeze(a)
                async with back.edit("add to a folder") as edit:
                    edit.add_track("c", into=b)
                assert await tree(back) == ["a", "b", "b/c"]
                async with front.edit("move") as edit:
                    edit.move_track(x, after=(await front.tracks())[1])
                assert await names(front) == ["y", "x"]
                await front.save()
                await close_tab(front)
            async with back.edit("move") as edit:
                edit.move_track(b, before=a)
            assert await tree(back) == ["b", "b/c", "a"]
            await back.save()
            await close_tab(back)

    asyncio.run(main())


def test_changes_sends_while_tracks_move():
    async def test(project):
        async with project.edit("add") as edit:
            a, b, c, d = (edit.add_track(name) for name in "abcd")
            edit.change_sends(b, lambda sends: [*sends, Send(d, volume_db=-3), Send(a, volume_db=-1), Send(d, volume_db=-4)])
        added = [(s.to, s.volume_db) for s in await b.sends()]
        assert added == [(a, pytest.approx(-1)), (d, pytest.approx(-3)), (d, pytest.approx(-4))]
        assert await a.sends() == []
        r = project._raw
        await r.SetTrackSendInfo_Value(b._handle, 0, 2, "B_MONO", 1)  # a Send does not tell this
        full = Send(c, -6, 0.5, True, from_channel=3, to_channel=5, channels=4, tap="pre-fader", midi=False)

        async with project.edit("change") as edit:
            edit.move_track(d, before=a)  # changes the numbers of the sends
            edit.set_track(b, channels=6)
            edit.change_sends(b, lambda sends: [replace(s, volume_db=-9) if s.to == d else s for s in sends])
            edit.change_sends(b, lambda sends: [s for s in sends if s.to != a] + [full])
            e = edit.add_track("e", before=d)
            edit.change_sends(b, lambda sends: [*sends, Send(e, channels=0), Send(e, channels=1, from_channel=2)])
        sends = await b.sends()
        assert [s.to for s in sends] == [e, e, d, d, c]
        assert sends[:2] == [Send(e, channels=0), Send(e, channels=1, from_channel=2)]
        assert [s.volume_db for s in sends[2:]] == [pytest.approx(v) for v in (-9, -9, -6)]
        assert replace(sends[4], volume_db=-6) == full
        assert [await r.GetTrackSendInfo_Value(b._handle, 0, i, "B_MONO") for i in range(5)] == [0, 0, 0, 1, 0]
        assert (await c.read()).channels == 8  # what arrives needs them

        assert await project.undo() == "change"
        assert [s.to for s in await b.sends()] == [a, d, d]
        assert await project.redo() == "change"
        again = [replace(s, volume_db=round(s.volume_db, 6)) for s in await b.sends()]  # REAPER's history rounds
        assert again == [replace(s, volume_db=round(s.volume_db, 6)) for s in sends]
        async with project.edit("remove a track") as edit:
            edit.remove(d)
        assert [s.to for s in await b.sends()] == [e, e, c]

    run(test)


def test_refuses_sends_that_cannot_work():
    async def test(project):
        tracks = await add_folders(project)
        a, b, d, folder = (tracks[name] for name in "abdF")
        async with project.edit("send") as edit:
            edit.change_sends(a, lambda sends: [Send(b)])
            edit.change_sends(folder, lambda sends: [Send(d)])
        for track, send, problem in (
            (d, Send(d), "lead its sound back"),
            (b, Send(a), "lead its sound back"),
            (d, Send(a), "lead its sound back"),  # a sends to b, which is in the folder, which sends to d
            (d, Send(tracks["e"], from_channel=3), "give it more"),
        ):
            with pytest.raises(ValueError, match=problem):
                async with project.edit("bad") as edit:
                    edit.change_sends(track, lambda sends: [*sends, send])
        with pytest.raises(TypeError):
            async with project.edit("bad") as edit:
                edit.change_sends(d, lambda sends: [a])
        assert await d.sends() == [] and await a.sends() == [Send(b)]
        assert await project.undo() == "send"
        async with project.edit("out of the folder") as edit:
            edit.set_track(b, main_send=False)
            edit.change_sends(folder, lambda sends: [Send(b)])
        assert await folder.sends() == [Send(b)]

    run(test)


def test_moves_items_at_any_tempo():
    async def test(project):
        async with project.edit("tempo") as edit:
            edit.set_tempo(Tempo(90, 3, 4))
        tempo = await project.tempo()
        assert (round(tempo.bpm, 6), tempo.numerator, tempo.denominator) == (90, 3, 4)
        _, item = await add_melody(project)
        async with project.edit("move") as edit:
            edit.set_item(item, start=10, length=5, muted=True)
        state = await item.read()
        assert (state.start, state.length, state.muted) == (pytest.approx(10), pytest.approx(5), True)
        assert close(await item.notes(), MELODY)
        async with project.edit("tempo") as edit:
            edit.set_tempo(Tempo(140))
        tempo = await project.tempo()
        assert (round(tempo.bpm, 6), tempo.numerator, tempo.denominator) == (140, 4, 4)
        assert (await item.read()).start == pytest.approx(10)
        assert await project._raw.CountTempoTimeSigMarkers(None) == 1

    run(test)


def test_changes_only_the_notes_that_differ():
    async def test(project):
        _, item = await add_melody(project)
        r = project._raw
        take = await r.GetActiveTake(item._handle)
        await r.MIDI_InsertCC(take, False, False, 0.0, 0xB0, 0, 1, 64)
        async with project.edit("transpose") as edit:
            edit.change_notes(item, lambda notes: [replace(n, pitch=n.pitch + 12) if n.pitch == 64 else n for n in notes])
            edit.change_notes(item, lambda notes: [*notes, Note(6, 1, 40)])
        assert close(await item.notes(), [MELODY[0], replace(MELODY[1], pitch=76), MELODY[2], Note(6, 1, 40)])
        assert (await r.MIDI_CountEvts(take))[2] == 1  # the controller is still there
        async with project.edit("clear") as edit:
            edit.change_notes(item, lambda notes: [])
        assert await item.notes() == []

    run(test)


def test_notes_changed_elsewhere_meanwhile_are_not_lost():
    async def test(project):
        _, item = await add_melody(project)
        r = project._raw
        take = await r.GetActiveTake(item._handle)
        seen = []

        def change(notes):
            if not seen:  # the user adds a note after the edit has read them
                r.MIDI_InsertNote(take, False, False, 5 * 960, 6 * 960, 0, 100, 90, False)
            seen.append(len(notes))
            return [replace(n, velocity=50) for n in notes]

        async with project.edit("soften") as edit:
            edit.change_notes(item, change)
        assert seen == [3, 4]
        assert [(n.pitch, n.velocity) for n in await item.notes()] == [(60, 50), (64, 50), (67, 50), (100, 50)]

    run(test)


def test_effects_keep_their_identity():
    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("synth")
            synth = edit.add_effect(track, "ReaSynth")
            equalizer = edit.add_effect(track, "ReaEQ")
            compressor = edit.add_effect(track, "ReaComp")
        assert await track.effects() == [synth, equalizer, compressor]
        async with project.edit("remove and set") as edit:
            edit.remove(synth)
            edit.remove(equalizer)
            edit.set_parameter(compressor, "Wet", 0.25)
            edit.set_parameter(compressor, "Wet (2)", 0.75)
        assert await track.effects() == [compressor]
        assert "ReaComp" in await compressor.name()
        parameters = {p.name: p for p in await compressor.parameters()}
        assert parameters["Wet"].value == pytest.approx(0.25) and parameters["Wet"].display
        assert parameters["Wet (2)"].value == pytest.approx(0.75)
        with pytest.raises(Error, match="no longer exists"):
            await synth.name()
        with pytest.raises(ValueError, match="no parameter named 'Nope'"):
            async with project.edit("bad") as edit:
                edit.set_parameter(compressor, "Nope", 0.5)

    run(test)


def test_effects_give_and_take_their_state():
    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("eq")
            first, second = edit.add_effect(track, "ReaEQ"), edit.add_effect(track, "ReaEQ")
            synth = edit.add_effect(track, "ReaSynth")

        async def gain(effect):
            return round((await effect.parameters())[1].value, 4)

        name = (await first.parameters())[1].name
        default = await first.state()
        assert "ReaEQ" in default.effect and await gain(first) != 0.25
        async with project.edit("turn") as edit:
            edit.set_parameter(first, name, 0.25)
        turned = await first.state()
        assert turned != default

        async with project.edit("copy") as edit:
            edit.set_state(second, turned)
        assert await gain(second) == 0.25
        assert await project.undo() == "copy"
        assert await second.state() == default and await gain(first) == 0.25

        calls = []

        def back(state):
            calls.append(state)
            return default

        async with project.edit("change") as edit:
            edit.change_state(first, back)
            edit.change_state(first, lambda state: turned if state == default else None)
            edit.change_state(second, lambda state: turned)
        assert calls == [turned] and await gain(first) == await gain(second) == 0.25

        with pytest.raises(Error, match="does not give its state"):
            await synth.state()
        with pytest.raises(ValueError, match="cannot be given to"):
            async with project.edit("other effect") as edit:
                edit.set_state(first, EffectState("VST: ReaComp (Cockos)", turned.data))
        with pytest.raises(ValueError, match="separate edits"):
            async with project.edit("both") as edit:
                edit.set_parameter(first, name, 0.1)
                edit.set_state(first, default)
        with pytest.raises(ValueError, match="not empty"):
            EffectState(default.effect, b"")

    run(test)


def test_sets_up_an_effect_in_the_edit_that_adds_it():
    async def test(project):
        async def history():
            return await project._raw.Undo_CanUndo2(None)

        async with project.edit("a source") as edit:
            source = edit.add_effect(edit.add_track("source"), "ReaEQ")
        name = (await source.parameters())[1].name
        async with project.edit("turn") as edit:
            edit.set_parameter(source, name, 0.25)
        state = await source.state()

        async def gain(effect):
            return round((await effect.parameters())[1].value, 4)

        async def check():
            track = (await project.tracks())[-1]
            given, turned, changed = await track.effects()
            assert await gain(given) == 0.25 and await given.state() == state
            assert await gain(turned) == 0.6 and await gain(changed) == 0.25
            assert await turned.automation("Wet") == [Point(0, 0.5), Point(4, 1.0)]
            assert [(p.position, round(p.value, 6)) for p in await track.automation("volume")] == [(2, -6)]
            assert len(await track.items()) == 1 and (await track.read()).volume_db == pytest.approx(-3)

        async with project.edit("another sound") as edit:
            edit.set_parameter(source, name, 0.7)
        other = await source.state()
        assert await project.undo() == "another sound"
        assert await source.state() == state != other

        async with project.edit("all at once") as edit:
            track = edit.add_track("new")
            given = edit.add_effect(track, "ReaEQ")
            turned, changed = edit.add_effect(track, "ReaEQ"), edit.add_effect(track, "ReaEQ")
            edit.set_state(given, state)
            edit.set_parameter(turned, name, 0.6)
            edit.change_state(changed, lambda before: replace(before, data=state.data))
            edit.change_automation(turned, "Wet", lambda _: [Point(0, 0.5), Point(4, 1.0)])
            edit.change_automation(track, "volume", lambda _: [Point(2, -6.0)])
            edit.set_track(track, volume_db=-3)
            edit.add_midi_item(track, start=0, length=1, notes=[Note(0, 1, 60)])
            edit.set_parameter(source, name, 0.4)
        assert await (await project.tracks())[-1].effects() == [given, turned, changed]
        await check()
        assert await gain(source) == 0.4
        assert await project.undo() == "all at once"
        assert await names(project) == ["source"] and await gain(source) == 0.25 and await history() == "turn"
        assert await project.redo() == "all at once"
        await check()
        assert await gain(source) == 0.4
        assert await project.undo() == "all at once"

        # What fails once the effect is there undoes all of the edit, and nothing else.
        for fail in (
            lambda edit, effect: edit.set_parameter(effect, "Nope", 0.5),
            lambda edit, effect: edit.set_state(effect, replace(state, effect="VST: Other (Nobody)")),
            lambda edit, effect: edit.change_state(effect, lambda _: None),
        ):
            with pytest.raises((ValueError, TypeError)):
                async with project.edit("bad") as edit:
                    edit.set_parameter(source, name, 0.9)
                    effect = edit.add_effect(edit.add_track("bad"), "ReaEQ")
                    fail(edit, effect)
            with pytest.raises((ValueError, TypeError)):
                async with project.edit("bad state") as edit:
                    edit.change_state(source, lambda before: replace(before, data=other.data))
                    fail(edit, edit.add_effect(edit.add_track("bad"), "ReaEQ"))
            assert await source.state() == state
            assert await names(project) == ["source"] and await gain(source) == 0.25 and await history() == "turn"
            with pytest.raises(ValueError, match="does not exist"):
                async with project.edit("late") as edit:
                    edit.set_parameter(effect, name, 0.5)
        assert await project.undo() == "turn"

    run(test)


def test_a_state_changed_meanwhile_is_read_again(monkeypatch):
    async def test(project):
        async with project.edit("add") as edit:
            effect = edit.add_effect(edit.add_track("eq"), "ReaEQ")
        name = (await effect.parameters())[1].name
        seen = []
        track, original = effect.track._handle, Effect._read_state

        async def read_then_turn(self):
            answer = await original(self)
            if not seen:  # as if the user turned a knob right after the state was read
                await project._raw.TrackFX_SetParamNormalized(track, 0, 1, 0.25)
            seen.append(answer[0])
            return answer

        monkeypatch.setattr(Effect, "_read_state", read_then_turn)
        async with project.edit("change") as edit:
            edit.change_state(effect, lambda state: state)
        assert len(seen) == 2 and seen[0] != seen[1]
        assert {p.name: p for p in await effect.parameters()}[name].value == pytest.approx(0.25)

    run(test)


def test_a_state_given_again_gets_what_the_effect_made_of_the_one_before(monkeypatch):
    async def test(project):
        async with project.edit("add") as edit:
            effect = edit.add_effect(edit.add_track("eq"), "ReaEQ")
        before, name = await effect.state(), (await effect.parameters())[1].name
        async with project.edit("turn") as edit:
            edit.set_parameter(effect, name, 0.75)
        given = await effect.state()
        assert await project.undo() == "turn" and await effect.state() == before
        track, original, got = effect.track._handle, Effect._read_state, []

        async def read_after_taking(self):
            answer = await original(self)
            if answer[0] == given and not got:  # as if the effect changed what it took, such as with what it loaded
                await project._raw.TrackFX_SetParamNormalized(track, 0, 1, 0.25)
                answer = await original(self)
            return answer

        monkeypatch.setattr(Effect, "_read_state", read_after_taking)
        async with project.edit("give twice") as edit:
            edit.set_state(effect, given)
            edit.change_state(effect, lambda state: got.append(state) or given)
            with pytest.raises(ValueError, match="more than once"):
                edit.remove(effect.track)
        monkeypatch.undo()
        assert len(got) == 1 and got[0] not in (given, before)
        assert await effect.state() == given
        assert await project.undo() == "give twice" and await effect.state() == before
        assert await project.redo() == "give twice" and await effect.state() == given

    run(test)


def test_parameters_taken_late_are_in_the_undo_history(monkeypatch):
    async def test(project):
        async with project.edit("add") as edit:
            effect = edit.add_effect(edit.add_track("eq"), "ReaEQ")
        name = (await effect.parameters())[1].name
        original, seen = Effect._read_state, []

        async def read_late(self):
            """As if the effect took the parameter only after a while, like many VST3 ones."""
            answer = await original(self)
            seen.append((answer, await project._raw.Undo_CanUndo2(None)))
            return seen[0][0] if len(seen) < 5 else answer

        monkeypatch.setattr(Effect, "_read_state", read_late)
        async with project.edit("turn") as edit:
            edit.set_parameter(effect, name, 0.25)
        assert len(seen) > 5 and {step for _, step in seen} == {"add"}  # the step ended after it was taken
        monkeypatch.undo()
        turned = await effect.state()
        assert await project.undo() == "turn"
        assert (await effect.state(), turned) == (seen[0][0][0], seen[-1][0][0])
        assert await project.redo() == "turn" and await effect.state() == turned

    run(test)


@pytest.mark.parametrize("master", [False, True])
def test_js_effects_give_and_take_their_state(master):
    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("js")
            source, eq = edit.add_effect(track, "JS: Channel Mapper-Downmixer (Cockos)"), edit.add_effect(track, "ReaEQ")
        if master:  # the library adds no effects there
            for fx in await (await project.master()).effects():
                await project._raw.TrackFX_Delete((await project.master())._handle, 0)
            for name in ("JS: Channel Mapper-Downmixer (Cockos)", "JS: 3-Band EQ", "ReaComp"):
                await project._raw.TrackFX_AddByName((await project.master())._handle, name, False, -1)
            track = await project.master()
            target, low, last = await track.effects()
        else:
            async with project.edit("add") as edit:
                target, low = edit.add_effect(track, "JS: Channel Mapper-Downmixer (Cockos)"), edit.add_effect(track, "JS: 3-Band EQ")
        effects = await track.effects()
        async with project.edit("turn") as edit:
            edit.set_parameter(source, "Volume 2", 0.25)
            edit.change_automation(low, "Low (dB)", lambda _: [Point(0, 0.2), Point(4, 0.8)])
        state, before = await source.state(), await target.state()
        assert state.effect == before.effect and state != before and b"<JS_SER" in state.data

        async def values(effect):
            return [round(p.value, 4) for p in await effect.parameters()]

        assert await values(target) != await values(source)
        async with project.edit("copy the state") as edit:
            edit.set_state(target, state)
            edit.change_state(low, lambda s: replace(s, data=s.data.replace(b" 200 0 2000 ", b" 250 -4 3000 ")))
            edit.change_automation(low, "High (dB)", lambda _: [Point(0, 0.6)])
        assert await target.state() == state and await values(target) == await values(source)
        assert await track.effects() == effects
        assert b" 250 -4 3000 " in (await low.state()).data and b"\n" not in (await low.state()).data
        assert [round(p.value, 6) for p in await low.automation("Low (dB)")] == [0.2, 0.8]
        assert [round(p.value, 6) for p in await low.automation("High (dB)")] == [0.6]
        assert await names(project) == ["js"]
        assert await project.undo() == "copy the state"
        assert await target.state() == before and await low.automation("High (dB)") == []
        assert await project.redo() == "copy the state"
        assert await target.state() == state and await track.effects() == effects
        with pytest.raises(ValueError, match="not one of a JS effect"):
            async with project.edit("bad") as edit:
                edit.change_state(low, lambda s: replace(s, data=b"0 0\n>\n<TRACK"))
        if not master:
            async with project.edit("new") as edit:
                new = edit.add_effect(track, "JS: Channel Mapper-Downmixer (Cockos)")
                edit.set_state(new, state)
            assert await new.state() == state
        else:
            for _ in effects:
                await project._raw.TrackFX_Delete(track._handle, 0)

    run(test)


def test_effects_without_a_state_take_parameters():
    async def test(project):
        async with project.edit("add") as edit:
            synth = edit.add_effect(edit.add_track("synth"), "ReaSynth")
        name, before = (await synth.parameters())[0].name, (await synth.parameters())[0].value
        async with project.edit("turn") as edit:
            edit.set_parameter(synth, name, 0.9)
            edit.set_parameter(synth, name, 0.25)
        assert (await synth.parameters())[0].value == pytest.approx(0.25)
        assert await project.undo() == "turn"
        assert (await synth.parameters())[0].value == pytest.approx(before)

    run(test)


def test_a_failed_edit_keeps_the_steps_before_it():
    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("eq")
        for _ in range(2):
            with pytest.raises(Error, match="no effect named"):
                async with project.edit("add") as edit:  # fails before it changes anything
                    edit.add_effect(track, "No Such Effect")
        assert await names(project) == ["eq"]
        assert await project.undo() == "add" and await names(project) == []
        assert await project.redo() == "add" and await names(project) == ["eq"]

    run(test)


def test_an_edit_whose_program_ends_while_it_is_done_is_taken_back(tmp_path):
    async def test(project):
        async with project.edit("before") as edit:
            effect = edit.add_effect(edit.add_track("eq"), "ReaEQ")
        name = (await effect.parameters())[1].name
        program = tmp_path / "ends.py"
        program.write_text(f"""
import asyncio, os
import reabridge
from reabridge import edit

async def end(*_):  # once the block of the edit is open, before it is closed
    os._exit(3)

async def main():
    async with reabridge.connect(host={HOST!r}, port={PORT}) as project:
        edit._Recorder._settle = end
        (track,) = await project.tracks()
        (effect,) = await track.effects()
        async with project.edit("cut short") as e:
            e.set_parameter(effect, {name!r}, 0.25)
            e.add_track("half")

asyncio.run(main())
""")
        ended = await asyncio.create_subprocess_exec(sys.executable, str(program))
        assert await ended.wait() == 3
        for _ in range(50):
            if await project._raw.Undo_CanRedo2(None):
                break
            await asyncio.sleep(0.1)
        assert await project._raw.Undo_CanRedo2(None) == "cut short (failed and taken back)"
        assert await names(project) == ["eq"]
        async with project.edit("after") as edit:
            edit.add_track("after")
        assert await project.undo() == "after"
        assert await project.undo() == "before"

    run(test)


def test_a_failed_edit_cannot_be_redone():
    async def test(project):
        async with project.edit("keep") as edit:
            edit.add_track("kept")
        with pytest.raises(Error, match="no effect named"):
            async with project.edit("break") as edit:
                edit.add_effect(edit.add_track("half"), "No Such Effect")
        assert await names(project) == ["kept"]
        with pytest.raises(Error, match="failed and was taken back"):
            await project.redo()
        assert await names(project) == ["kept"]
        assert await project.undo() == "keep" and await names(project) == []
        assert await project.redo() == "keep" and await names(project) == ["kept"]

    run(test)


def test_a_failed_edit_gives_effects_their_state_back():
    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("eq")
            first, second = edit.add_effect(track, "ReaEQ"), edit.add_effect(track, "ReaEQ")
        default = await first.state()
        async with project.edit("turn") as edit:
            edit.set_parameter(first, (await first.parameters())[1].name, 0.25)
        turned = await first.state()
        with pytest.raises(Error, match="no effect named"):
            async with project.edit("fails") as edit:
                edit.set_state(second, turned)
                edit.change_state(first, lambda _: default)
                edit.add_effect(track, "No Such Effect")
        with pytest.raises(Error, match="no effect named"):
            async with project.edit("fails") as edit:
                edit.set_parameter(first, (await first.parameters())[1].name, 0.75)
                edit.add_effect(track, "No Such Effect")
        assert await first.state() == turned and await second.state() == default
        assert await project.undo() == "turn" and await first.state() == default

    run(test)


def test_an_edit_that_fails_after_setting_a_parameter_closes_its_step():
    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("eq")
            first, second = edit.add_effect(track, "ReaEQ"), edit.add_effect(track, "ReaEQ")
        default, name = await first.state(), (await first.parameters())[1].name
        with pytest.raises(ValueError, match="too large"):  # found after the parameter is set
            async with project.edit("fails") as edit:
                edit.set_parameter(first, name, 0.75)
                edit.set_state(second, EffectState(default.effect, bytes(48 * 1024 * 1024)))
        assert await first.state() == default
        assert await project._raw.Undo_CanUndo2(None) == "add"
        async with project.edit("turn") as edit:
            edit.set_parameter(first, name, 0.25)
        async with project.edit("name") as edit:
            edit.set_track(track, name="changed")
        assert await project.undo() == "name"
        turned = await first.state()
        async with project.edit("both") as edit:
            edit.set_parameter(first, name, 0.5)
            edit.set_state(second, turned)
        assert await second.state() == turned != await first.state()
        assert await project.undo() == "both" and await first.state() == turned and await second.state() == default
        assert await project.undo() == "turn" and await first.state() == default

    run(test)


def test_a_canceled_edit_is_completed():
    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("eq")
            effect = edit.add_effect(track, "ReaEQ")
        name, default = (await effect.parameters())[1].name, await effect.state()
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.1):  # while the edit waits for the effect
                async with project.edit("turn") as edit:
                    edit.set_parameter(effect, name, 0.25)
        async with project.edit("name") as edit:
            edit.set_track(track, name="changed")
        assert await project.undo() == "name" and await names(project) == ["eq"]
        assert await effect.state() != default
        assert await project.undo() == "turn" and await effect.state() == default

    run(test)


def test_a_failed_edit_leaves_nothing_behind():
    async def test(project):
        track, item = await add_melody(project)
        with pytest.raises(Error, match="no effect named 'No Such Effect'"):
            async with project.edit("fails") as edit:
                added = edit.add_track("half done")
                edit.set_track(track, name="changed")
                edit.change_notes(item, lambda notes: [])
                edit.add_effect(added, "No Such Effect")
        assert await names(project) == ["melody"]
        assert close(await item.notes(), MELODY)
        with pytest.raises(ValueError, match="does not exist"):
            await added.read()

        with pytest.raises(ZeroDivisionError):
            async with project.edit("discarded") as edit:
                edit.remove(track)
                1 / 0
        assert await names(project) == ["melody"]

        async with project.edit("still works") as edit:
            edit.set_track(track, name="changed")
        assert await project.undo() == "still works"
        assert await project.undo() == "add a melody"
        assert await project.tracks() == []

    run(test)


def test_using_what_was_deleted_fails_the_edit():
    async def test(project):
        track, item = await add_melody(project)
        async with project.edit("delete") as edit:
            edit.remove(track)
        for change in (
            lambda edit: edit.set_track(track, name="x"),
            lambda edit: edit.add_midi_item(track, start=0, length=1),
            lambda edit: edit.change_notes(item, lambda notes: notes),
            lambda edit: edit.add_effect(track, "ReaEQ"),
            lambda edit: edit.remove(item),
            lambda edit: edit.add_track("y", after=track),
        ):
            with pytest.raises(Error, match="no longer exists"):
                async with project.edit("too late") as edit:
                    edit.add_track("half done")
                    change(edit)
            assert await project.tracks() == []

    run(test)


def test_edits_at_the_same_time_do_not_mix():
    async def test(project):
        async def add(name):
            async with project.edit(name) as edit:
                track = edit.add_track(name)
                edit.add_effect(track, "ReaEQ")
                edit.add_midi_item(track, start=0, length=4, notes=[Note(0, 1, 60)])
            return name, track

        added = await asyncio.gather(*(add(f"track {i}") for i in range(4)))
        for name, track in added:
            assert (await track.read()).name == name
            assert len(await track.items()) == len(await track.effects()) == 1
        for left in (3, 2, 1, 0):
            assert (await project.undo()).startswith("track ")
            assert len(await project.tracks()) == left

    run(test)


def test_reads_raise_no_error_but_their_own(monkeypatch):
    async def broken(*_):
        raise capnp.KjException("disconnected: the test closed it")

    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("colored")
            edit.set_track(track, color="#ff8000")
            edit.add_midi_item(track, start=0, length=1)
        r = project._raw
        for name in ("ColorFromNative", "CountTakes", "Audio_IsRunning"):
            monkeypatch.setattr(r, name, broken)
        with pytest.raises(Error, match="connection to REAPER is closed"):
            await track.read()
        with pytest.raises(Error, match="connection to REAPER is closed"):
            await track.items()
        with pytest.raises(Error, match="connection to REAPER is closed"):
            await project.undo()

    run(test)


@pytest.mark.parametrize(
    "make",
    [
        lambda: Note(0, 1, 128),
        lambda: Note(0, 1, 60, velocity=0),
        lambda: Note(0, 1, 60, channel=0),
        lambda: Note(-1, 1, 60),
        lambda: Note(0, 0, 60),
        lambda: Note(math.nan, 1, 60),
        lambda: Controller(0, 128, 1),
        lambda: Controller(0, "pitch bend", 8192),
        lambda: Controller(0, 1, -1),
        lambda: Controller(0, 1, 1, shape="square"),
        lambda: Controller(0, 1, 1, shape="linear", tension=0.5),
        lambda: Tempo(0),
        lambda: Tempo(120, 4, 3),
    ],
)
def test_values_reaper_cannot_hold_cannot_be_made(make):
    with pytest.raises(ValueError):
        make()


def test_rejects_bad_changes_at_once():
    async def test(project):
        track, item = await add_melody(project)
        async with project.edit("bad") as edit:
            for change in (
                lambda: edit.set_track(track, volume_db=math.nan),
                lambda: edit.set_track(track, volume_db=13),
                lambda: edit.set_track(track, pan=2),
                lambda: edit.set_track(track, color="red"),
                lambda: edit.set_track(track, channels=3),
                lambda: Send(track, volume_db=13),
                lambda: Send(track, channels=3),
                lambda: Send(track, from_channel=0),
                lambda: Send(track, tap="somewhere"),
                lambda: edit.add_midi_item(track, start=0, length=1, notes=[Note(0, 2, 60)]),
                lambda: edit.add_midi_item(track, start=-1, length=1),
                lambda: edit.add_track("two\nlines"),
            ):
                with pytest.raises(ValueError):
                    change()
            with pytest.raises(TypeError):
                edit.change_notes(track, lambda notes: notes)
        with pytest.raises(ValueError, match="async with"):
            edit.add_track("late")
        assert await names(project) == ["melody"]

    run(test)


def connect(path, **options):
    return reabridge.connect(path, host=HOST, port=PORT, **options)


async def replace_the_file_of_its_tab(project, path):
    """Opens another file in the tab of the project, as File > Open does."""
    index, _ = await reabridge.files.find_tab(project._raw, project.path)
    await project._raw.SelectProjectInstance(project._raw.EnumProjects(index))
    await project._raw.Main_openProject(f"noprompt:{path}")


async def close_tab(project):
    index, _ = await reabridge.files.find_tab(project._raw, project.path)
    await project._raw.SelectProjectInstance(project._raw.EnumProjects(index))
    await project._raw.Main_OnCommand(40860, 0)


def test_shows_items_added_behind_another_tab(tmp_path, at_reaper):
    async def main():
        async def drawn(project):
            """Whether REAPER has a place to draw each item at."""
            return [await project._raw.GetMediaItemInfo_Value(item._handle, "I_LASTH") > 0
                    for track in await project.tracks() for item in await track.items()]

        async def bring_to_front(project):
            index, _ = await reabridge.files.find_tab(project._raw, project.path)
            await project._raw.SelectProjectInstance(project._raw.EnumProjects(index))
            await asyncio.sleep(0.5)

        a_path, b_path = at_reaper(tmp_path / "a.rpp"), at_reaper(tmp_path / "b.rpp")
        async with connect(b_path, create=True) as b:
            async with connect(a_path, create=True):
                pass
            await bring_to_front(b)
            async with connect(a_path) as a:
                await add_melody(a)
                await add_melody(a)
                await a.undo()
                await a.redo()
                await a.save(at_reaper(tmp_path / "renamed.rpp"))
                assert await drawn(a) == [False, False]
            async with connect(at_reaper(tmp_path / "renamed.rpp")) as a:  # by another connection than the edits
                await bring_to_front(a)
                assert await drawn(a) == [True, True]
                await close_tab(a)
            await close_tab(b)

    asyncio.run(main())


def test_works_on_the_project_of_a_path_whatever_is_in_front(tmp_path, at_reaper):
    a_path, b_path = tmp_path / "a" / "song.rpp", tmp_path / "b" / "song.rpp"

    async def main():
        with pytest.raises(Error, match="does not exist"):
            async with connect(at_reaper(a_path)):
                pass
        async with connect(at_reaper(a_path), create=True) as a:
            assert a.path == at_reaper(a_path) and a_path.exists()
            track, item = await add_melody(a)
            async with a.edit("add a synth") as edit:
                edit.add_effect(track, "ReaSynth")
            async with connect(at_reaper(b_path), create=True) as b:  # now in front
                async with b.edit("add") as edit:
                    edit.add_track("of b")
                async with a.edit("change a") as edit:
                    edit.set_tempo(Tempo(60))
                    edit.add_track("of a")
                    edit.change_notes(item, lambda notes: notes[:1])
                assert await names(a) == ["melody", "of a"]
                assert await names(b) == ["of b"]
                assert (round((await a.tempo()).bpm), round((await b.tempo()).bpm)) == (60, 120)
                await a.save()
                assert "of a" in a_path.read_text() and "of b" not in b_path.read_text()
                assert (await a._raw.EnumProjects(-1))[1] == at_reaper(b_path)
                await a.render(at_reaper(tmp_path / "new" / "a.wav"))
                assert (await a._raw.EnumProjects(-1))[1] == at_reaper(b_path)
                with wave.open(str(tmp_path / "new" / "a.wav")) as audio:
                    assert audio.getnframes() / audio.getframerate() == pytest.approx(12 + 1, abs=0.1)
                    assert any(audio.readframes(audio.getnframes()))
                assert await a.undo() == "change a"
                assert await names(b) == ["of b"]

                # Other spellings of the path reach the same tab.
                async with connect(at_reaper(tmp_path) + "//x/../a/song.rpp") as same:
                    assert await names(same) == ["melody"]
                await b.save()  # REAPER asks before it closes one with changes
                await close_tab(b)
                with pytest.raises(Error, match="no longer open"):
                    await b.save()
            with pytest.raises(Error, match="connection to REAPER is closed"):
                await b.save()
            await a.save()
            await close_tab(a)
            async with connect(at_reaper(a_path)) as reopened:
                assert await names(reopened) == ["melody"]
                # The track of before is found again only if REAPER puts the project where it was.
                (found,) = await reopened.tracks()
                try:
                    assert await found.read() == await track.read()
                except Error as e:
                    assert "no longer exists" in str(e)
                await close_tab(reopened)

    asyncio.run(main())


def test_notes_keep_their_places_when_a_project_of_another_tempo_is_in_front(tmp_path, at_reaper):
    async def main():
        async with connect(at_reaper(tmp_path / "back.rpp"), create=True) as back:
            async with back.edit("add") as edit:
                edit.set_tempo(Tempo(195))
                track = edit.add_track("melody")
                edit.add_midi_item(track, start=96, length=8, notes=[Note(0, 0.5, 36), Note(2, 1, 38)])
            # The tempo changes within the item too.
            (change,) = await back._read(lambda r, project: [r.TimeMap2_QNToTime(project, 98.0)])
            await back._raw.SetTempoTimeSigMarker(None, -1, change, -1, -1, 70.0, 0, 0, False)
            (item,) = await track.items()
            before = await item.notes()
            assert [(n.start, n.length) for n in before] == [(0, 0.5), (2, 1)]
            async with connect(at_reaper(tmp_path / "front.rpp"), create=True) as front:
                async with front.edit("tempo") as edit:
                    edit.set_tempo(Tempo(120))
                assert await item.notes() == before
                async with back.edit("add notes") as edit:
                    edit.change_notes(item, lambda notes: [*notes, Note(4, 1, 40)])
                    edit.add_midi_item(track, start=110, length=4, notes=[Note(1, 2, 50)])
                behind = [await i.notes() for i in await track.items()]
                assert [[(n.start, n.length) for n in notes] for notes in behind] == [
                    [(0, 0.5), (2, 1), (4, 1)],
                    [(1, 2)],
                ]
                await front.save()
                await close_tab(front)
            assert [await i.notes() for i in await track.items()] == behind
            await back.save()
            await close_tab(back)

    asyncio.run(main())


def test_never_touches_the_file_that_replaced_the_project(tmp_path, at_reaper):
    async def main():
        async with connect(at_reaper(tmp_path / "other.rpp"), create=True) as other:
            async with other.edit("add") as edit:
                edit.add_track("other")
            await other.save()
            await close_tab(other)
        async with connect(at_reaper(tmp_path / "song.rpp"), create=True) as project:
            track, _ = await add_melody(project)
            await project.save()
            await replace_the_file_of_its_tab(project, at_reaper(tmp_path / "other.rpp"))
            for use in (project.tracks, project.save, project.undo, track.read, project.tempo):
                with pytest.raises(Error, match="no longer"):
                    await use()
            with pytest.raises(Error, match="no longer open"):
                async with project.edit("add") as edit:
                    edit.add_track("wrong")
            with pytest.raises(Error, match="no longer open"):
                await project.render(at_reaper(tmp_path / "x.wav"))
            async with connect(at_reaper(tmp_path / "other.rpp")) as other:
                assert await names(other) == ["other"]
                await close_tab(other)

    asyncio.run(main())


def test_saves_a_project_that_has_no_file(tmp_path, at_reaper):
    async def test(project):
        assert project.path is None
        await add_melody(project)
        with pytest.raises(ValueError, match="no file yet"):
            await project.save()
        (tmp_path / "taken.rpp").write_text("precious")
        with pytest.raises(Error, match="already exists"):
            await project.save(at_reaper(tmp_path / "taken.rpp"))
        assert (tmp_path / "taken.rpp").read_text() == "precious"
        for nowhere in (tmp_path / "taken.rpp", tmp_path / "taken.rpp" / "nope"):
            with pytest.raises(Error, match="cannot make the directory"):
                await project.save(at_reaper(nowhere / "song.rpp"))
        for bad in ("song.rpp", "/tmp/song.wav", "/tmp/.rpp"):
            with pytest.raises(ValueError, match="path must"):
                await project.save(bad)
        (tmp_path / "empty").mkdir()
        await project.save(at_reaper(tmp_path / "empty" / "song.rpp"))
        assert project.path == at_reaper(tmp_path / "empty" / "song.rpp")
        assert await names(project) == ["melody"]
        async with project.edit("add") as edit:
            edit.add_track("second")
        await project.save()
        assert "second" in (tmp_path / "empty" / "song.rpp").read_text()
        await project._raw.Main_OnCommand(41929, 0)  # an unsaved project for the other tests
        await close_tab(project)

    run(test)


def test_reads_what_an_audio_item_plays(tmp_path, at_reaper):
    with wave.open(str(tmp_path / "tone.wav"), "wb") as audio:
        audio.setparams((1, 2, 44100, 0, "NONE", ""))
        audio.writeframes(bytes(2 * 44100 * 2))  # 2 seconds

    async def test(project):
        r = project._raw
        async with project.edit("add a track") as edit:
            track = edit.add_track("audio")
        await r.SetOnlyTrackSelected(track._handle)
        await r.SetEditCurPos(0, False, False)
        await r.InsertMedia(at_reaper(tmp_path / "tone.wav"), 0)
        (item,) = await track.items()
        assert type(item) is AudioItem
        assert await item.audio() == Audio(at_reaper(tmp_path / "tone.wav"), 0, 1, False, 0)

        take = await r.GetActiveTake(item._handle)
        await r.SetMediaItemInfo_Value(item._handle, "D_VOL", 0.5)
        await r.SetMediaItemTakeInfo_Value(take, "D_VOL", -0.5)  # with the polarity turned
        await r.SetMediaItemTakeInfo_Value(take, "D_STARTOFFS", 0.5)
        await r.SetMediaItemTakeInfo_Value(take, "D_PLAYRATE", 1.25)
        async with project.edit("shorten") as edit:
            edit.set_item(item, length=0.8)  # 0.4 seconds, which play 0.5 seconds of the file
        before = await item.audio()
        assert (before.start_seconds, before.rate, before.reversed) == (0.5, 1.25, False)
        assert before.volume_db == pytest.approx(-12.04, abs=0.01)

        # The item plays the same part of the file when it is looped, and from its end when reversed.
        await r.SelectAllMediaItems(None, False)
        await r.SetMediaItemSelected(item._handle, True)
        await r.Main_OnCommand(40547, 0)
        assert (await item.audio()).start_seconds == pytest.approx(0.5)
        await r.Main_OnCommand(40547, 0)
        await r.Main_OnCommand(41051, 0)
        reversed_ = await item.audio()
        assert reversed_.reversed and reversed_.start_seconds == pytest.approx(1.0)

        async with project.edit("remove") as edit:
            edit.remove(item)
        with pytest.raises(Error, match="no longer exists"):
            await item.audio()

    run(test)


def test_shifts_the_pitch_of_audio(tmp_path, at_reaper):
    def level(path, pitch):  # of a pitch in the first half second
        values, rate = samples(path)
        values = values[: rate // 2]
        turns = [2 * math.pi * 440 * 2 ** ((pitch - 69) / 12) * i / rate for i in range(len(values))]
        return math.hypot(*(sum(map(math.prod, zip(values, map(f, turns)))) for f in (math.sin, math.cos)))

    async def test(project):
        async with project.edit("add") as edit:
            edit.set_tempo(Tempo(120))
            synth = edit.add_track("synth")
            edit.add_effect(synth, "ReaSynth")
            edit.add_midi_item(synth, start=0, length=4, notes=[Note(0, 4, 69)])
        tone = tmp_path / "tone.wav"
        await project.render(at_reaper(tone), end=4)
        async with project.edit("record") as edit:
            edit.remove(synth)
            item = edit.add_audio_item(edit.add_track("tone"), Audio(at_reaper(tone), pitch=-2), start=0)
        assert (await item.audio()).pitch == pytest.approx(-2)
        lower = tmp_path / "lower.wav"
        await project.render(at_reaper(lower), end=2)
        assert level(lower, 67) > 10 * level(lower, 69)
        async with project.edit("higher") as edit:
            edit.set_audio(item, replace(await item.audio(), pitch=3))
        assert (await item.audio()).pitch == pytest.approx(3)
        with pytest.raises(ValueError, match="pitch"):
            Audio(at_reaper(tone), pitch=49)

    run(test)


def test_places_audio_files(tmp_path, at_reaper):
    steps = (0.1, 0.2, 0.4, 0.8)  # the level of each half second
    name = 'it\'s "loud".wav' if at_reaper(tmp_path).startswith("/") else "it's loud.wav"
    with wave.open(str(tmp_path / name), "wb") as audio:
        audio.setparams((1, 2, 48000, 0, "NONE", ""))
        for step in steps:
            audio.writeframes(struct.pack("<h", round(step * 32767)) * 24000)
    path = at_reaper(tmp_path / name)

    def heard(file, *seconds):
        with wave.open(str(file)) as audio:
            size, rate = audio.getsampwidth(), audio.getframerate()
            levels = []
            for second in seconds:
                audio.setpos(int(second * rate))
                levels.append(int.from_bytes(audio.readframes(1)[:size], "little", signed=True) / 2 ** (8 * size - 1))
            return levels

    async def main():
        async with connect(at_reaper(tmp_path / "song.rpp"), create=True) as project, connect(
            at_reaper(tmp_path / "front.rpp"), create=True
        ) as front:  # works behind another tab
            async with project.edit("place") as edit:
                edit.set_tempo(Tempo(60))
                track = edit.add_track("audio")
                whole = edit.add_audio_item(track, Audio(path), start=1)
                part = edit.add_audio_item(track, Audio(path, 0.5, volume_db=-6), start=4, length=1, name="part")
                back = edit.add_audio_item(track, Audio(path, 1.5, reversed=True), start=6)
                fast = edit.add_audio_item(track, Audio(path, 1.0, rate=2, keeps_pitch=False), start=8)
            items = await track.items()
            assert items == [whole, part, back, fast] and all(type(item) is AudioItem for item in items)
            states = [await item.read() for item in items]
            assert [(s.name, s.start, round(s.length, 6)) for s in states] == [
                (name, 1, 2), ("part", 4, 1), (name, 6, 1.5), (name, 8, 0.5)]
            assert await whole.audio() == Audio(path)
            read = await part.audio()
            assert replace(read, volume_db=-6) == Audio(path, 0.5, volume_db=-6) and read.volume_db == pytest.approx(-6)
            assert await back.audio() == Audio(path, 1.5, reversed=True)
            assert await fast.audio() == Audio(path, 1.0, rate=2, keeps_pitch=False)
            await project.render(at_reaper(tmp_path / "a.wav"))
            assert heard(tmp_path / "a.wav", 1.25, 2.75, 4.25, 4.75, 6.25, 7.25, 8.1, 8.4) == pytest.approx(
                [0.1, 0.8, 0.1, 0.2, 0.4, 0.1, 0.4, 0.8], abs=0.01)

            async with project.edit("change") as edit:
                edit.set_audio(whole, Audio(path, 2.0, reversed=True, volume_db=-6))
                edit.set_audio(back, Audio(path, 0.5))
                edit.remove(fast)
            assert (await whole.read()) == states[0]
            assert (await back.audio()) == Audio(path, 0.5)
            await project.render(at_reaper(tmp_path / "b.wav"))
            assert heard(tmp_path / "b.wav", 1.25, 2.75, 6.25, 7.25) == pytest.approx([0.4, 0.05, 0.2, 0.8], abs=0.01)
            await project.undo()
            assert await whole.audio() == Audio(path) and await track.items() == items

            (tmp_path / "text.wav").write_text("no sound")
            for bad in (Audio(at_reaper(tmp_path / "missing.wav")), Audio(at_reaper(tmp_path / "text.wav")), Audio(path, 2.0)):
                with pytest.raises(Error, match="cannot read|ends after"):
                    async with project.edit("fail") as edit:
                        edit.add_track("not added")
                        edit.add_audio_item(track, bad, start=0)
            assert await names(project) == ["audio"] and await track.items() == items
            with pytest.raises(ValueError, match="backwards"):
                Audio(path, reversed=True)
            await project.save()  # REAPER asks about changes otherwise
            await close_tab(project)
            await close_tab(front)

    asyncio.run(main())


def test_reads_whether_the_project_plays_and_where():
    async def test(_):
        async with reabridge.connect(apart=True, host=HOST, port=PORT) as project:  # one with an audio device
            r = project._raw
            async with project.edit("tempo") as edit:
                edit.set_tempo(Tempo(120))
            await r.SetEditCurPos2(None, 2.0, False, False)
            stopped = await project.transport()
            await project.play()
            try:
                await asyncio.sleep(0.5)
                playing = await project.transport()
                await project.play()  # goes on from where it plays
                going_on = await project.transport()
            finally:
                await project.stop()
            ended = await project.transport()
        assert (stopped.playing, stopped.paused, stopped.recording) == (False, False, False)
        assert stopped.position == stopped.cursor == pytest.approx(4)
        assert (playing.playing, playing.paused) == (True, False)
        assert playing.position > 4 and playing.cursor == pytest.approx(4)
        assert going_on.playing and going_on.position >= playing.position
        assert (ended.playing, ended.paused) == (False, False)

    run(test)


def test_plays_from_a_position_and_tells_where_the_project_ends():
    async def test(_):
        async with reabridge.connect(apart=True, host=HOST, port=PORT) as project:  # one with an audio device
            empty = await project.length()
            async with project.edit("add an item") as edit:
                edit.set_tempo(Tempo(120))
                edit.add_midi_item(edit.add_track("notes"), start=4, length=4, notes=[Note(0, 1, 60)])
            length = await project.length()
            await project.play(5)  # in the item: REAPER may stop at the end of the project
            try:
                await asyncio.sleep(0.3)
                playing = await project.transport()
                await project.play(2)  # plays on from there
                moved = await project.transport()
            finally:
                await project.stop()
            with pytest.raises(ValueError):
                await project.play(-1)
        assert (empty, length) == (0, pytest.approx(8))
        assert playing.playing and playing.position > 5 and playing.cursor == pytest.approx(5)
        assert moved.playing and 2 <= moved.position < 3 and moved.cursor == pytest.approx(2)

    run(test)


def test_opens_and_closes_the_window_of_an_effect():
    async def test(project):
        async with project.edit("add a compressor") as edit:
            track = edit.add_track("compressed")
            effect = edit.add_effect(track, "ReaComp")
        before = await effect.shown()
        await effect.show()
        opened = await effect.shown()
        await effect.hide()
        closed = await effect.shown()
        assert (before, opened, closed) == (False, True, False)

    run(test)


def test_launches_a_program_on_the_machine_reaper_runs_on(tmp_path, at_reaper):
    made = tmp_path / "launched"

    async def test(project):
        if (await project._raw.GetOS()).startswith("Win"):
            command = f'cmd.exe /c type nul > "{at_reaper(made)}"'
        else:
            command = f"touch '{made}'"
        await project.launch(command)
        for _ in range(100):
            if made.exists():
                break
            await asyncio.sleep(0.1)
        assert made.exists()
        with pytest.raises(TypeError):
            await project.launch(None)
        with pytest.raises(ValueError):
            await project.launch("  ")

    run(test)


def test_reads_the_master_track():
    async def test(project):
        master = await project.master()
        assert master == await project.master()
        assert (await master.read()).volume_db == pytest.approx(0)
        await project._raw.TrackFX_AddByName(master._handle, "ReaComp", False, -1)
        (effect,) = await master.effects()
        async with project.edit("wet") as edit:
            edit.set_parameter(effect, "Wet", 0.5)
            for refused in ({"name": "x"}, {"main_send": False}, {"polarity_inverted": True}):
                with pytest.raises(ValueError, match="the master track"):
                    edit.set_track(master, **refused)
            with pytest.raises(TypeError):
                edit.remove(master)
        async with project.edit("remove") as edit:
            edit.remove(effect)
        assert await master.effects() == []

        before = await master.read()
        changes = {"volume_db": -6.5, "pan": 0.25, "muted": True, "soloed": True, "color": "#102030", "channels": 4}
        async with project.edit("set the master") as edit:
            edit.set_track(master, **changes)
        after = await master.read()
        assert {name: getattr(after, name) for name in changes} == {**changes, "volume_db": pytest.approx(-6.5)}
        assert await project.undo() == "set the master"
        assert await master.read() == before

    run(test)


def test_paths_are_understood_for_any_system():
    check = reabridge.files.check_path
    assert check("//songs//x/../song.rpp", ".rpp") == "/songs/song.rpp"
    assert check("C:/songs/../a/Song.RPP", ".rpp") == "C:\\a\\Song.RPP"
    assert reabridge.files.split_path("C:\\a\\Song.RPP") == ("C:\\a", "Song.RPP")


async def files_of_other_reapers(project):
    r = project._raw
    directory = await r.GetResourcePath()
    names = set()
    for path in (directory, reabridge.files.join_path(directory, "reabridge")):
        await r.EnumerateFiles(path, -1)  # read the disk again
        for index in itertools.count():
            if not (name := await r.EnumerateFiles(path, index)):
                break
            if name.startswith(("reabridge-", "copy-", "problem-")):
                names.add(name)
    return names


async def nothing_is_left(project, before):
    """Of the REAPERs started since then. The one under test may itself run apart from another."""
    async with asyncio.timeout(20):
        while await files_of_other_reapers(project) - before:
            await asyncio.sleep(0.5)


def test_works_in_a_reaper_apart_from_the_one_in_use(tmp_path, at_reaper):
    async def test(project):
        before = await files_of_other_reapers(project)
        async with project.edit("add an effect") as edit:
            eq = edit.add_effect(edit.add_track("mine"), "JS: 3-Band EQ")
        state = await eq.state()
        async with reabridge.connect(apart=True, host=HOST, port=PORT) as other:
            assert other.path is None and await other._raw.Audio_IsRunning()
            async with other.edit("try it") as edit:
                track = edit.add_track("tried")
                edit.add_midi_item(track, start=0, length=2, notes=[Note(0, 1, 60)])
                edit.add_effect(track, "ReaSynth")
                edit.set_state(edit.add_effect(track, "JS: 3-Band EQ"), state)
            assert (await names(other), await names(project)) == (["tried"], ["mine"])
            await other.render(at_reaper(tmp_path / "tried.wav"))
            await other.save(at_reaper(tmp_path / "tried.rpp"))
        with wave.open(str(tmp_path / "tried.wav")) as audio:
            assert any(audio.readframes(audio.getnframes()))
        path = at_reaper(tmp_path / "tried.rpp")
        async with reabridge.connect(path, apart=True, host=HOST, port=PORT) as other:
            assert await names(other) == ["tried"]
            assert await reabridge.files.find_tab(project._raw, path) is None
        with pytest.raises(Error, match="does not exist"):
            async with reabridge.connect(at_reaper(tmp_path / "no.rpp"), apart=True, host=HOST, port=PORT):
                pass
        await nothing_is_left(project, before)

    run(test)


def test_opens_a_copy_of_a_project_in_a_reaper_apart():
    async def test(project):
        before = await files_of_other_reapers(project)
        async with project.edit("add a track") as edit:
            edit.add_track("unsaved")

        async def as_it_is():
            return await project._read(lambda r, handle: [r.IsProjectDirty(handle), r.Undo_CanUndo2(handle)])

        was = (project.path, await as_it_is())
        async with project.apart() as copy:
            assert copy.path != project.path and await names(copy) == ["unsaved"]
            async with copy.edit("add another") as edit:
                edit.add_track("in the copy")
            assert (await names(copy), await names(project)) == (["unsaved", "in the copy"], ["unsaved"])
        assert (project.path, await as_it_is()) == was
        await nothing_is_left(project, before)

    run(test)


def test_a_reaper_apart_takes_a_port_nobody_answers_on(monkeypatch):
    async def test(project):
        picks = iter([PORT, 23456])  # the first is taken by the REAPER under test
        monkeypatch.setattr(reabridge.apart.random, "choice", lambda _: next(picks))
        async with reabridge.connect(apart=True, host=HOST, port=PORT) as other:
            assert (await other._raw.get_ini_file()).endswith("reabridge-23456.ini")

    run(test)


def test_ends_a_hidden_reaper_only_when_it_waits_for_an_answer():
    async def test(project):
        if (await project._raw.GetResourcePath()).startswith("/"):
            pytest.skip("only on Windows are the windows out of sight, so that nobody could answer")

        async def idle():
            async with reabridge.connect(apart=True, host=HOST, port=PORT) as other:
                await asyncio.sleep(75)  # more than the minute it gets to answer
                assert await other.tracks() == []

        async def asking():
            async with reabridge.connect(apart=True, host=HOST, port=PORT) as other:
                await other._raw.ShowMessageBox("nobody sees this", "a question", 0)

        async with asyncio.timeout(150), asyncio.TaskGroup() as group:
            group.create_task(idle())
            with pytest.raises(Error, match="nobody sees this"):
                await asking()

    run(test)


def test_renders_to_a_wav_file(tmp_path, at_reaper):
    path = tmp_path / "out.wav"

    async def test(project):
        before = await files_of_other_reapers(project)
        with pytest.raises(Error, match="empty"):
            await project.render(at_reaper(path))
        track, _ = await add_melody(project)
        async with project.edit("add a synth") as edit:
            edit.add_effect(track, "ReaSynth")
        pattern = await project._raw.GetSetProjectInfo_String(None, "RENDER_PATTERN", "", False)
        last_step = await project._raw.Undo_CanUndo2(None)
        await project.render(at_reaper(path))
        assert await project._raw.Undo_CanUndo2(None) == last_step
        assert await project._raw.GetSetProjectInfo_String(None, "RENDER_PATTERN", "", False) == pattern
        with wave.open(str(path)) as audio:
            assert audio.getnframes() / audio.getframerate() == pytest.approx(6 + 1, abs=0.1)  # 12 quarters, and the tail
            assert any(audio.readframes(audio.getnframes()))
        with pytest.raises(Error, match="already exists"):
            await project.render(at_reaper(path))
        with pytest.raises(ValueError):
            await project.render("relative.wav")
        with pytest.raises(ValueError, match="same"):
            await project.render(at_reaper(tmp_path / "a.wav"), at_reaper(tmp_path / "a.wav"))
        cases = [at_reaper(tmp_path / "case.wav"), at_reaper(tmp_path / "CASE.wav")]
        if cases[0].startswith("/"):  # two files
            await project.render(*cases)
            assert (tmp_path / "case.wav").exists() and (tmp_path / "CASE.wav").exists()
        else:
            with pytest.raises(ValueError, match="same"):
                await project.render(*cases)

        others = [tmp_path / "it's at 50% & more.wav", tmp_path / "third.wav"]
        await asyncio.gather(*(project.render(at_reaper(other)) for other in others))  # each from its own copy
        others += [tmp_path / "takes" / "1.wav", tmp_path / "2.wav"]
        await project.render(*map(at_reaper, others[-2:]))  # both from one copy
        for other in others:
            with wave.open(str(other)) as audio:
                assert any(audio.readframes(audio.getnframes()))
        await nothing_is_left(project, before)

    run(test)


def samples(path):
    """Of the left channel, and how many there are in a second."""
    with wave.open(str(path)) as audio:
        data = audio.readframes(audio.getnframes())
        size = audio.getnchannels() * 3
        return [int.from_bytes(data[i : i + 3], "little", signed=True) for i in range(0, len(data), size)], audio.getframerate()


def heard(path, pitch):
    """Whether a note of this pitch sounds in the first half second."""
    values, rate = samples(path)
    values = values[: rate // 2]
    turns = [2 * math.pi * 440 * 2 ** ((pitch - 69) / 12) * i / rate for i in range(len(values))]
    level = math.hypot(*(sum(map(math.prod, zip(values, map(f, turns)))) for f in (math.sin, math.cos))) / len(values)
    return level > 2**23 / 1000


def test_renders_tracks_alone_and_a_part_of_the_project(tmp_path, at_reaper):
    async def test(project):
        async with project.edit("add") as edit:
            edit.set_tempo(Tempo(120))
            first, folder = edit.add_track("first"), edit.add_track("folder")
            second = edit.add_track("second", into=folder)
            for track, pitch in ((first, 60), (second, 67)):
                edit.add_effect(track, "ReaSynth")
                edit.add_midi_item(track, start=0, length=8, notes=[Note(0, 8, pitch)])
            edit.set_track(first, soloed=True)  # by the user, which counts where no Solo is asked for
        last_step = await project._raw.Undo_CanUndo2(None)
        names = ["as it is", "first", "second", "folder", "both"]
        files = {name: tmp_path / f"{name}.wav" for name in names}
        paths = {name: at_reaper(file) for name, file in files.items()}
        await project.render(
            paths["as it is"],
            Solo(paths["first"], first),
            Solo(paths["second"], second),
            Solo(paths["folder"], folder),
            Solo(paths["both"], first, second),
            start=3,
            end=5,
        )
        notes = {name: (heard(file, 60), heard(file, 67)) for name, file in files.items()}
        assert notes == {
            "as it is": (True, False),
            "first": (True, False),
            "second": (False, True),
            "folder": (False, True),
            "both": (True, True),
        }
        for file in files.values():
            values, rate = samples(file)
            assert len(values) == rate  # 2 quarters
        assert await project._raw.Undo_CanUndo2(None) == last_step
        assert [(await track.read()).soloed for track in (first, second, folder)] == [True, False, False]

        path = at_reaper(tmp_path / "end.wav")
        await project.render(path, start=6)
        values, rate = samples(tmp_path / "end.wav")
        assert len(values) == 2 * rate  # 2 quarters, and the tail

        path = at_reaper(tmp_path / "no.wav")
        with pytest.raises(Error, match="ends before"):
            await project.render(path, start=8)
        with pytest.raises(ValueError, match="after start"):
            await project.render(path, start=4, end=4)
        with pytest.raises(ValueError, match="at least one"):
            Solo(path)
        with pytest.raises(TypeError):
            Solo(path, await project.master())
        async with project.edit("remove") as edit:
            edit.remove(second)
        with pytest.raises(Error, match="no longer exists"):
            await project.render(Solo(path, second))
        assert not (tmp_path / "no.wav").exists()

    run(test)


def test_renders_without_the_effects_of_the_master_track(tmp_path, at_reaper):
    async def test(project):
        master = await project.master()
        async with project.edit("add") as edit:
            track = edit.add_track("note")
            edit.add_effect(track, "ReaSynth")
            edit.add_midi_item(track, start=0, length=4, notes=[Note(0, 4, 60)])
            quiet = edit.add_effect(master, "JS: Volume Adjustment")
        async with project.edit("quiet") as edit:
            edit.set_parameter(quiet, (await quiet.parameters())[0].name, 0.0)
        files = {name: tmp_path / f"{name}.wav" for name in ("through", "without")}
        try:
            await project.render(
                Solo(at_reaper(files["through"]), track),
                Solo(at_reaper(files["without"]), track, master_effects=False),
                end=2,
                allow_silence=True,
            )
            assert await project._raw.GetMediaTrackInfo_Value(master._existing(), "I_FXEN") == 1.0
        finally:  # the master track stays for the other tests
            async with project.edit("remove") as edit:
                edit.remove(quiet)
        assert not heard(files["through"], 60) and heard(files["without"], 60)
        with pytest.raises(TypeError, match="True or False"):
            Solo(at_reaper(files["without"]), track, master_effects=None)

    run(test)


def test_fades_items_in_and_out(tmp_path, at_reaper):
    def level(values, rate, second):  # of a steady tone, around a moment
        window = values[int((second - 0.01) * rate) : int((second + 0.01) * rate)]
        return math.sqrt(sum(value * value for value in window) / len(window))

    async def test(project):
        async with project.edit("add") as edit:
            edit.set_tempo(Tempo(120))
            synth = edit.add_track("synth")
            edit.add_effect(synth, "ReaSynth")
            edit.add_midi_item(synth, start=0, length=8, notes=[Note(0, 8, 69)])
        tone = tmp_path / "tone.wav"
        await project.render(at_reaper(tone), end=8)
        async with project.edit("record") as edit:  # fades are heard on audio, not on what MIDI plays
            edit.remove(synth)
            item = edit.add_audio_item(edit.add_track("tone"), Audio(at_reaper(tone)), start=0)
        async with project.edit("fade") as edit:
            edit.set_item(item, fade_in=Fade(2, "fast start"), fade_out=Fade(4, "fast end"))
        state = await item.read()
        assert (state.fade_in.shape, state.fade_out.shape) == ("fast start", "fast end")
        assert (state.fade_in.length, state.fade_out.length) == (pytest.approx(2), pytest.approx(4))
        assert (state.start, state.length) == (pytest.approx(0), pytest.approx(8))

        file = tmp_path / "faded.wav"
        await project.render(at_reaper(file), end=8)
        values, rate = samples(file)
        steady = level(values, rate, 1.5)
        assert level(values, rate, 0.5) / steady == pytest.approx(0.75, abs=0.05)  # 1 - (1 - x)^2 halfway in
        assert level(values, rate, 3.0) / steady == pytest.approx(0.25, abs=0.05)  # x^2 backwards halfway out

        async with project.edit("unfade") as edit:
            edit.set_item(item, fade_in=Fade())
        assert (await item.read()).fade_in == Fade() and (await item.read()).fade_out.shape == "fast end"
        with pytest.raises(ValueError, match="longer than it"):
            async with project.edit("too long") as edit:
                edit.set_item(item, fade_in=Fade(5))
        with pytest.raises(ValueError, match="shape is one of"):
            Fade(1, "sudden")

    run(test)


def test_a_file_begins_without_the_sound_of_the_one_before(tmp_path, at_reaper):
    async def test(project):
        async with project.edit("add") as edit:
            edit.set_tempo(Tempo(120))
            loud, quiet = edit.add_track("loud"), edit.add_track("quiet")
            for track, start in ((loud, 0), (quiet, 3)):
                edit.add_midi_item(track, start=start, length=4 - start, notes=[Note(0, 4 - start, 60)])
                edit.add_effect(track, "ReaSynth")
                edit.add_effect(track, "ReaDelay")
                edit.add_effect(track, "ReaVerbate")
        files = [tmp_path / "loud.wav", tmp_path / "quiet.wav"]
        await project.render(Solo(at_reaper(files[0]), loud), Solo(at_reaper(files[1]), quiet), end=4)
        (before, rate), (values, _) = map(samples, files)
        assert any(before[-rate // 10 :])
        assert not any(values[:rate])
        assert any(values[rate:])

    run(test)


def test_tells_when_only_silence_was_rendered(tmp_path, at_reaper):
    async def test(project):
        async with project.edit("add") as edit:
            track, empty = edit.add_track("synth"), edit.add_track("empty")
            edit.add_effect(track, "ReaSynth")
            edit.add_midi_item(track, start=0, length=2, notes=[Note(0, 1, 60)])
        silent, sound = tmp_path / "silent.wav", tmp_path / "sound.wav"
        outputs = [Solo(at_reaper(silent), empty), at_reaper(sound)]
        with pytest.raises(Error, match="silence.*silent.wav$"):
            await project.render(*outputs)
        assert not any(samples(silent)[0]) and any(samples(sound)[0])
        await project.render(*outputs, overwrite=True, allow_silence=True)
        for name, volume in (("faint", -125), ("clipped", 12)):
            async with project.edit(name) as edit:
                edit.set_track(track, volume_db=volume)
            await project.render(at_reaper(tmp_path / f"{name}.wav"))
        assert max(samples(tmp_path / "faint.wav")[0]) < 10
        assert max(samples(tmp_path / "clipped.wav")[0]) == 2**23 - 1

    run(test)


def test_renders_over_a_file_only_when_told_to(tmp_path, at_reaper):
    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("synth")
            edit.add_effect(track, "ReaSynth")
            edit.add_midi_item(track, start=0, length=2, notes=[Note(0, 1, 60)])
        files = [tmp_path / name for name in ("a.wav", "it's (b) %PATH% \u2019c\u2019 !.wav")]
        other = tmp_path / "other.wav"
        for file in (*files, other):
            file.write_bytes(b"old")
        with pytest.raises(Error, match="already exists"):
            await project.render(*map(at_reaper, files))
        assert [file.read_bytes() for file in files] == [b"old"] * 2
        await project.render(*map(at_reaper, files), overwrite=True)
        assert all(any(samples(file)[0]) for file in files)
        assert other.read_bytes() == b"old"

    run(test)


def test_sends_carry_the_sound(tmp_path, at_reaper):
    async def loudest(project, name):
        path = tmp_path / name
        await project.render(at_reaper(path), allow_silence=True)
        with wave.open(str(path)) as audio:
            data = audio.readframes(audio.getnframes())
        samples = [abs(int.from_bytes(data[i : i + 3], "little", signed=True)) for i in range(0, len(data), 3)]
        return max(samples[::2]), max(samples[1::2])

    async def test(project):
        async with project.edit("add") as edit:
            synth, middle, out = (edit.add_track(name) for name in ("synth", "middle", "out"))
            edit.add_midi_item(synth, start=0, length=1, notes=[Note(0, 1, 60)])
            edit.add_effect(synth, "ReaSynth")
            edit.set_track(synth, main_send=False)
            edit.set_track(middle, main_send=False)
            edit.change_sends(synth, lambda _: [Send(middle, to_channel=3)])
            edit.change_sends(middle, lambda _: [Send(out, from_channel=3)])
        left, right = await loudest(project, "through.wav")
        assert left == right > 100000
        async with project.edit("other channels") as edit:
            edit.change_sends(middle, lambda sends: [replace(s, from_channel=1) for s in sends])
        assert await loudest(project, "silent.wav") == (0, 0)
        async with project.edit("one channel, softer") as edit:
            edit.change_sends(middle, lambda sends: [replace(s, from_channel=3, channels=1, volume_db=-6) for s in sends])
        soft = await loudest(project, "one.wav")
        assert soft == (pytest.approx(left * 10 ** (-6 / 20), rel=0.01),) * 2

    run(test)


def test_freezes_and_unfreezes_tracks():
    async def contents(tracks):
        return [([await each.read() for each in await track.items()], len(await track.effects())) for track in tracks]

    async def test(project):
        track, item = await add_melody(project)
        async with project.edit("add") as edit:
            edit.set_track(track, volume_db=-6, channels=4)
            synth = edit.add_effect(track, "ReaSynth")
            bus, folder = edit.add_track("bus"), edit.add_track("folder")
            inside = edit.add_track("inside", into=folder)
            edit.add_midi_item(inside, start=0, length=2, notes=[Note(0, 1, 60)])
            edit.change_sends(track, lambda _: [Send(bus, from_channel=3)])
        tracks = await project.tracks()
        before, sends = await contents(tracks), await track.sends()
        await project._raw.SetMediaTrackInfo_Value(bus._handle, "I_SELECTED", 1.0)
        (short,) = await inside.items()
        await project._raw.SetMediaItemSelected(short._handle, True)
        await project._raw.Main_OnCommand(40290, 0)  # the time selection, to the selected item
        assert (await project._raw.GetSet_LoopTimeRange(False, False, False))[1] == pytest.approx(1)

        async with project.edit("freeze") as edit:
            edit.freeze(track)
            edit.freeze(inside)
        state = await track.read()
        assert state.frozen and state.volume_db == pytest.approx(-6)
        assert not (await bus.read()).frozen
        (recording,) = await track.items()
        assert isinstance(recording, AudioItem)
        place = await recording.read()
        assert place.start == pytest.approx(4) and place.length >= 8
        assert await track.effects() == [] and await track.sends() == sends
        selected = [await project._raw.GetMediaTrackInfo_Value(each._handle, "I_SELECTED") for each in tracks]
        assert selected == [0, 1, 0, 0]
        assert await project.undo() == "freeze"
        assert await contents(tracks) == before
        assert await project.redo() == "freeze"

        async with project.edit("unfreeze") as edit:
            edit.unfreeze(track)
            edit.unfreeze(inside)
        assert await contents(tracks) == before and not (await track.read()).frozen
        assert close(await item.notes(), MELODY) and len(await synth.parameters()) > 0

        # A folder and a bus take in what they get from others.
        async with project.edit("freeze both") as edit:
            edit.freeze(bus)
            edit.freeze(folder)
        assert await track.sends() == [] and not (await inside.read()).main_send
        async with project.edit("unfreeze both") as edit:
            edit.unfreeze(bus)
            edit.unfreeze(folder)
        assert await contents(tracks) == before and await track.sends() == sends
        await project._raw.Main_OnCommand(40635, 0)  # no time selection

    run(test)


def test_takes_back_only_its_own_step():
    """What a freeze that REAPER did in part relies on, which a test cannot make REAPER do."""

    async def test(project):
        async with project.edit("mine") as edit:
            edit.add_track("mine")
        async with project.edit("another") as edit:
            edit.add_track("another")
        assert not await project._undo_step("mine")
        assert await names(project) == ["mine", "another"]
        assert await project._undo_step("another")
        assert await names(project) == ["mine"]

    run(test)


def test_refuses_to_freeze_what_cannot_be():
    async def test(project):
        track, item = await add_melody(project)
        async with project.edit("add") as edit:
            bus, folder, empty = (edit.add_track(name) for name in ("bus", "folder", "empty"))
            inside = edit.add_track("inside", into=folder)
            edit.add_midi_item(inside, start=0, length=2)
            edit.set_track(inside, main_send=False)
            edit.change_sends(track, lambda _: [Send(bus, muted=True)])

        async def refused(what, match):
            async with asyncio.timeout(20):  # REAPER would show an error and wait
                with pytest.raises((Error, ValueError), match=match):
                    async with project.edit("freeze") as edit:
                        edit.freeze(what)

        for silent in (bus, folder, empty):
            await refused(silent, "no items, or are muted")
        async with project.edit("mute the item") as edit:
            edit.set_item(item, muted=True)
        await refused(track, "no items, or are muted")
        async with project.edit("mute the track") as edit:
            edit.set_item(item, muted=False)
            edit.set_track(track, muted=True)
        await refused(track, "no items, or are muted")
        with pytest.raises(Error, match="is not frozen"):
            async with project.edit("unfreeze") as edit:
                edit.unfreeze(track)
        with pytest.raises(ValueError, match="nothing else"):
            async with project.edit("both") as edit:
                edit.freeze(track)
                edit.set_track(track, muted=False)
        async with project.edit("new") as edit:
            with pytest.raises(ValueError, match="after the one that adds it"):
                edit.freeze(edit.add_track("new"))
            edit.freeze(track)
            with pytest.raises(ValueError, match="only once"):
                edit.unfreeze(track)
            edit._freezes.clear()
        assert await project.undo() == "new"
        assert await project.undo() == "mute the track"

    run(test)


def test_changes_controllers():
    async def test(project):
        track, item = await add_melody(project)
        take = await project._raw.GetActiveTake(item._handle)
        for place, message in ((0.0, 0xC0), (960.0, 0xC0), (960.0, 0xA0)):  # others, which are no Controllers
            await project._raw.MIDI_InsertCC(take, False, False, place, message, 0, 5, 1)
        bends = [
            Controller(0, "pitch bend", -2400, shape="linear"),
            Controller(0, 11, 100, channel=3, shape="slow start and end"),
            Controller(1, "pitch bend", 8191, shape="bezier", tension=-0.5),
            Controller(1, 64, 127, muted=True),
            Controller(1.5, "pressure", 90),
            Controller(2, "pitch bend", -8192, shape="fast start"),
            Controller(2, "pitch bend", 0, shape="fast end"),
        ]
        async with project.edit("bend") as edit:
            edit.change_controllers(item, lambda controllers: [*controllers, *reversed(bends[:5]), *bends[5:]])
            edit.change_notes(item, lambda notes: notes[:2])

        def same(found, expected):
            key = lambda c: (round(c.start, 6), str(c.kind))
            return sorted(map(key, found)) == sorted(map(key, expected)) and {
                replace(c, start=round(c.start, 6), tension=round(c.tension, 6)) for c in found
            } == set(expected)

        found = await item.controllers()
        assert same(found, bends) and [c.value for c in found[-2:]] == [-8192, 0]
        assert close(await item.notes(), MELODY[:2])
        assert (await project._raw.MIDI_CountEvts(take))[2] == 10

        async with project.edit("softer") as edit:
            edit.change_controllers(item, lambda found: [replace(c, value=50) if c.kind == 11 else c for c in found[1:]])
        expected = [replace(c, value=50) if c.kind == 11 else c for c in found[1:]]
        assert same(await item.controllers(), [replace(c, start=round(c.start, 6)) for c in expected])
        assert (await project._raw.MIDI_CountEvts(take))[2] == 9
        assert await project.undo() == "softer"
        assert await item.controllers() == found
        async with project.edit("new") as edit:
            new = edit.add_midi_item(track, start=20, length=2, controllers=bends[:2])
            edit.change_controllers(new, lambda controllers: [*controllers, bends[2]])
            with pytest.raises(ValueError, match="after the end"):
                edit.add_midi_item(track, start=20, length=2, controllers=[Controller(3, 1, 1)])
        assert same(await new.controllers(), bends[:3])

    run(test)


def test_pitch_bend_is_heard(tmp_path, at_reaper):
    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("synth")
            edit.add_effect(track, "ReaSynth")
            bends = [Controller(1, "pitch bend", 0, shape="linear"), Controller(2, "pitch bend", 8191)]
            edit.add_midi_item(track, start=0, length=4, notes=[Note(0, 4, 69)], controllers=bends)
        path = tmp_path / "bend.wav"
        await project.render(at_reaper(path))
        with wave.open(str(path)) as audio:
            rate, data = audio.getframerate(), audio.readframes(audio.getnframes())
        left = [int.from_bytes(data[i : i + 3], "little", signed=True) for i in range(0, len(data), 6)]

        def pitch(start, end):  # in semitones from the first one
            part = left[int(start * rate / 2) : int(end * rate / 2)]  # two quarter notes a second
            return 12 * math.log2(sum(a < 0 <= b for a, b in zip(part, part[1:])) / (end - start) * 2 / 440)

        assert pitch(0.1, 0.9) == pytest.approx(0, abs=0.1)
        assert 0.5 < pitch(1.4, 1.6) < 1.5
        assert pitch(2.1, 3.9) == pytest.approx(2, abs=0.1)

    run(test)


def test_automates_tracks_and_effects():
    def close_points(found, expected):
        return len(found) == len(expected) and all(
            (math.isclose(a.value, b.value, abs_tol=1e-4) or a.value == b.value)
            and math.isclose(a.position, b.position, abs_tol=1e-6)
            and (a.shape, round(a.tension, 4)) == (b.shape, b.tension)
            for a, b in zip(found, expected)
        )

    async def test(project):
        track, _ = await add_melody(project)
        async with project.edit("add") as edit:
            edit.set_tempo(Tempo(90))
            effect = edit.add_effect(track, "ReaSynth")
            other = edit.add_effect(track, "ReaComp")
        master = await project.master()
        points = {
            "volume": [Point(0, 12), Point(1, 0, "hold"), Point(1, -6.5, "bezier", 0.25), Point(8, -100), Point(9, -math.inf)],
            "pan": [Point(0, -1), Point(2, 0.5, "slow start and end"), Point(4, 0)],
            "muted": [Point(0, 0, "hold"), Point(4, 1, "hold")],
        }
        both = [(of, name) for of in (track, master) for name in points if of is track or name != "muted"]
        for of, name in both:
            assert await of.automation(name) == []
        with pytest.raises(ValueError, match="no automation named 'muted'"):
            await master.automation("muted")
        assert await effect.automation("Attack") == []
        async with project.edit("automate") as edit:
            for name in points:
                edit.change_automation(track, name, lambda _, name=name: reversed(points[name][::-1]))
                if name != "muted":
                    edit.change_automation(master, name, lambda _, name=name: points[name])
            edit.change_automation(effect, "Attack", lambda _: [Point(1, 0.25, "fast start"), Point(3, 1)])
            edit.change_automation(effect, "Attack", lambda known: [Point(0, 0, "fast end"), *known])
            edit.change_automation(other, "Threshold", lambda _: [Point(0, 0.5)])
        for of, name in both:
            assert close_points(await of.automation(name), points[name]), (of, name, await of.automation(name))
        attack = [Point(0, 0, "fast end"), Point(1, 0.25, "fast start"), Point(3, 1)]
        assert close_points(await effect.automation("Attack"), attack)
        assert close_points(await other.automation("Threshold"), [Point(0, 0.5)])

        async with project.edit("change") as edit:
            edit.change_automation(track, "volume", lambda known: [replace(p, value=p.value - 1) for p in known])
            edit.change_automation(track, "pan", lambda _: [])
            edit.change_automation(effect, "Attack", lambda _: [])
        assert close_points(await track.automation("volume"), [replace(p, value=p.value - 1) for p in points["volume"]])
        assert await track.automation("pan") == await effect.automation("Attack") == []
        assert await project.undo() == "change"
        assert close_points(await effect.automation("Attack"), attack)
        assert await project.undo() == "automate"
        assert await track.automation("volume") == await effect.automation("Attack") == []

        async with project.edit("nothing") as edit:
            for what, name, value, match in (
                (track, "width", 0, "is one of"), (track, "pan", 1.5, "between"), (effect, "Attack", -0.1, "between")
            ):
                with pytest.raises(ValueError, match=match):
                    async with project.edit("wrong") as wrong:
                        wrong.change_automation(what, name, lambda _, value=value: [Point(0, value)])
        with pytest.raises(ValueError, match="no parameter"):
            async with project.edit("wrong") as wrong:
                wrong.change_automation(effect, "Nothing", lambda _: [])

    run(test)


def test_duplicates_tracks_and_items():
    async def test(project):
        async with project.edit("add") as edit:
            edit.set_tempo(Tempo(120))
            folder = edit.add_track("folder")
            synth = edit.add_track("synth", into=folder)
            edit.add_effect(synth, "ReaSynth")
            item = edit.add_midi_item(synth, start=0, length=4, notes=MELODY)
            after = edit.add_track("after")
        r = project._raw
        await r.SetMediaTrackInfo_Value(after._existing(), "I_SELECTED", 1.0)  # by the user, which stays
        await r.SetMediaItemInfo_Value(item._existing(), "B_UISEL", 1.0)
        async with project.edit("duplicate") as edit:
            copy = edit.duplicate(synth)
            moved = edit.duplicate(item, start=8)
            next_to = edit.duplicate(item)
        assert await names(project) == ["folder", "synth", "synth", "after"]
        assert copy != synth and await copy.folder() == folder
        assert [await e.parameters() for e in await copy.effects()] == [await e.parameters() for e in await synth.effects()]
        (copied,) = await copy.items()
        assert await copied.notes() == MELODY and copied != item
        assert [((await i.read()).start, await i.notes()) for i in (moved, next_to)] == [(8, MELODY), (4, MELODY)]
        assert [await r.GetMediaTrackInfo_Value(t._existing(), "I_SELECTED") for t in await project.tracks()] == [0, 0, 0, 1]
        assert [await r.GetMediaItemInfo_Value(i._existing(), "B_UISEL") for i in (item, moved, next_to)] == [1, 0, 0]
        async with project.edit("change the copy") as edit:
            edit.change_notes(moved, lambda notes: notes[:1])
        assert await item.notes() == MELODY  # not linked

        async with project.edit("folder") as edit:
            edit.duplicate(folder)
        assert await names(project) == ["folder", "synth", "synth", "folder", "synth", "synth", "after"]
        await project.undo()
        await project.undo()
        assert await project.undo() == "duplicate"
        assert await names(project) == ["folder", "synth", "after"] and await synth.items() == [item]

        with pytest.raises(ValueError, match="changes nothing else"):
            async with project.edit("both") as edit:
                edit.duplicate(synth)
                edit.add_track("more")

    run(test)


def test_places_and_moves_effects():
    async def test(project):
        async with project.edit("add") as edit:
            track, other = edit.add_track("chain"), edit.add_track("other")
            first, second = edit.add_effect(track, "ReaEQ"), edit.add_effect(track, "ReaComp")
            elsewhere = edit.add_effect(other, "ReaEQ")
        wet = (await first.parameters())[0].name
        moved = (await second.parameters())[0].name
        async with project.edit("automate") as edit:
            edit.change_automation(second, moved, lambda _: [Point(0, 0.2), Point(4, 0.8)])
        async with project.edit("place") as edit:
            third = edit.add_effect(track, "ReaDelay", before=first)
            edit.move_effect(second, before=first)
            edit.set_parameter(first, wet, 0.3)  # found where it was before the edit
        assert await track.effects() == [third, second, first]
        assert (await first.parameters())[0].value == pytest.approx(0.3)
        assert [point.value for point in await second.automation(moved)] == pytest.approx([0.2, 0.8])
        async with project.edit("to the end") as edit:
            edit.move_effect(third)
        assert await track.effects() == [second, first, third]
        assert await project.undo() == "to the end" and await track.effects() == [third, second, first]
        assert await project.undo() == "place" and await track.effects() == [first, second]

        master = await project.master()
        before = await master.effects()
        async with project.edit("master") as edit:
            equalizer = edit.add_effect(master, "ReaEQ")
            compressor = edit.add_effect(master, "ReaComp", before=equalizer)
        assert await master.effects() == [*before, compressor, equalizer]
        async with project.edit("remove") as edit:
            edit.remove(equalizer)
        assert await master.effects() == [*before, compressor]
        await project.undo()
        await project.undo()
        assert await master.effects() == before

        async with project.edit("wrong") as edit:
            with pytest.raises(ValueError, match="another track"):
                edit.move_effect(first, before=elsewhere)
            with pytest.raises(ValueError, match="itself"):
                edit.move_effect(first, before=first)
            edit.move_effect(first)
            with pytest.raises(ValueError, match="places effects"):
                edit.remove(first)
        assert await track.effects() == [second, first]

    run(test)


def test_parameters_and_their_automation_have_one_scale():
    async def test(project):
        async with project.edit("add") as edit:
            effect = edit.add_effect(edit.add_track("eq"), "ReaEQ")
        gain = next(p.name for p in await effect.parameters() if p.name.startswith("Gain"))
        r, track = project._raw, effect.track._existing()
        index = [p.name for p in await effect.parameters()].index(gain)
        for value in (0.199, 0.5975, 0.9):
            async with project.edit("set") as edit:
                edit.set_parameter(effect, gain, value)
                edit.change_automation(effect, gain, lambda _: [Point(0, value), Point(4, value)])
            (held, _, _) = await r.TrackFX_GetParam(track, 0, index)
            envelope = await r.GetFXEnvelope(track, 0, index, False)
            (_, automated, *_) = await r.Envelope_Evaluate(envelope, 0.5, 0, 0)
            assert automated == pytest.approx(held)
            assert [point.value for point in await effect.automation(gain)] == pytest.approx([value, value])

    run(test)


def test_automation_has_only_the_points_it_was_given():
    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("eq")
            eq = edit.add_effect(track, "ReaEQ")
        for points in ([(1, 0.5)], [(0, 0.2), (4, 0.8)], [(2, 0.5)], [(0, 0.1)], [], [(3, 0.4)]):
            async with project.edit("write") as edit:
                for of, name in ((eq, "Wet"), (track, "volume"), (track, "pan")):
                    edit.change_automation(of, name, lambda _: [Point(*point) for point in points])
            for of, name in ((eq, "Wet"), (track, "volume"), (track, "pan")):
                assert [(p.position, round(p.value, 6)) for p in await of.automation(name)] == points

    run(test)


def test_automation_is_heard(tmp_path, at_reaper):
    async def loudness(project, name):
        """In dB, on the left and the right, at a position."""
        path = tmp_path / name
        await project.render(at_reaper(path))
        with wave.open(str(path)) as audio:
            rate, data = audio.getframerate(), audio.readframes(audio.getnframes())
        samples = [int.from_bytes(data[i : i + 3], "little", signed=True) for i in range(0, len(data), 3)]

        def at(position):
            part = samples[int(position * rate / 2) * 2 :][: rate // 20 * 2]
            return [20 * math.log10(max(map(abs, part[side::2])) / 2**23 + 1e-9) for side in (0, 1)]

        return at

    async def test(project):
        async with project.edit("add") as edit:
            track = edit.add_track("synth")
            edit.add_effect(track, "ReaSynth")
            edit.add_midi_item(track, start=0, length=8, notes=[Note(0, 8, 69)])
        before = await loudness(project, "plain.wav")
        async with project.edit("automate") as edit:
            edit.change_automation(
                track, "volume", lambda _: [Point(2, 0), Point(4, -20), Point(6, -20, "hold"), Point(7, -math.inf)]
            )
            edit.change_automation(track, "pan", lambda _: [Point(1, 0, "hold"), Point(1.5, 1, "hold"), Point(2, 0)])
        after = await loudness(project, "automated.wav")
        assert after(0.5) == pytest.approx(before(0.5), abs=0.1)
        assert after(1.6)[0] < -100 and after(1.6)[1] == pytest.approx(before(1.6)[1], abs=0.1)
        assert -18 < after(3)[0] - before(3)[0] < -2
        for position in (4.5, 6.8):
            assert after(position) == pytest.approx([each - 20 for each in before(position)], abs=0.2)
        assert max(after(7.1)) < -100 < min(before(7.1))

    run(test)
