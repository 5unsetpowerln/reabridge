"""Tests against a running REAPER with the plug-in loaded (`mise run test` starts one)."""

import asyncio
import os
import struct
import wave

import capnp
import pytest

from reabridge import raw

HOST = os.environ.get("REABRIDGE_HOST", raw.client.DEFAULT_HOST)
PORT = int(os.environ.get("REABRIDGE_PORT", raw.client.DEFAULT_PORT))


def run(test):
    """Runs test(reaper) on a fresh connection to a project without tracks."""

    async def main():
        async with raw.connect(HOST, PORT) as reaper:
            for i in reversed(range(await reaper.CountTracks(None))):
                await reaper.DeleteTrack(reaper.GetTrack(None, i))
            return await test(reaper)

    return asyncio.run(main())


def test_returns_the_value_of_a_function():
    async def test(reaper):
        assert (await reaper.GetAppVersion()).startswith("7.")

    run(test)


def test_creates_and_names_a_track():
    async def test(reaper):
        await reaper.InsertTrackAtIndex(0, True)
        track = await reaper.GetTrack(None, 0)
        assert isinstance(track, raw.Handle) and track.kind == "MediaTrack"
        assert await reaper.GetSetMediaTrackInfo_String(track, "P_NAME", "drums", True) == (True, "drums")
        assert await reaper.GetTrackName(track) == (True, "drums")
        assert await reaper.CountTracks(None) == 1

    run(test)


def test_answers_output_parameters_after_the_return_value():
    async def test(reaper):
        await reaper.InsertTrackAtIndex(0, True)
        track = await reaper.GetTrack(None, 0)
        await reaper.SetMediaTrackInfo_Value(track, "D_VOL", 0.5)
        await reaper.SetMediaTrackInfo_Value(track, "D_PAN", -0.25)
        assert await reaper.GetTrackUIVolPan(track) == (True, pytest.approx(0.5), pytest.approx(-0.25))

    run(test)


def test_answers_large_texts_whole():
    async def test(reaper):
        await reaper.InsertTrackAtIndex(0, True)
        track = await reaper.GetTrack(None, 0)
        large = "x" * (6 * 1024 * 1024)  # REAPER itself reads such a value back cut to 4 MiB
        assert (await reaper.GetSetMediaTrackInfo_String(track, "P_EXT:large", large, True))[0]
        ok, chunk = await reaper.GetTrackStateChunk(track, False)
        assert ok and len(chunk) > len(large) and chunk.rstrip().endswith(">")

    run(test)


def test_passes_a_handle_before_its_answer_arrives():
    async def test(reaper):
        await reaper.InsertTrackAtIndex(0, True)
        track = reaper.GetTrack(None, 0)
        reaper.GetSetMediaTrackInfo_String(track, "P_NAME", "pipelined", True)
        assert await reaper.GetTrackName(track) == (True, "pipelined")

    run(test)


def test_answers_none_for_a_missing_object():
    async def test(reaper):
        assert await reaper.GetTrack(None, 5) is None

    run(test)


def test_fails_a_call_on_a_deleted_object():
    async def test(reaper):
        await reaper.InsertTrackAtIndex(0, True)
        track = await reaper.GetTrack(None, 0)
        await reaper.DeleteTrack(track)
        with pytest.raises(Exception, match="no longer exists"):
            await reaper.GetTrackName(track)

    run(test)


def test_a_handle_never_reaches_another_object():
    async def test(reaper):
        for _ in range(20):  # REAPER often reuses the address of what it freed
            await reaper.InsertTrackAtIndex(0, True)
            deleted = await reaper.GetTrack(None, 0)
            await reaper.DeleteTrack(deleted)
            await reaper.InsertTrackAtIndex(0, True)
            with pytest.raises(Exception, match="no longer exists"):
                await reaper.GetTrackName(deleted)

    run(test)


def test_handles_follow_their_objects_through_undo_and_redo():
    async def test(reaper):
        await reaper.Undo_BeginBlock2(None)
        tracks = []
        for i in range(6):
            await reaper.InsertTrackAtIndex(i, True)
            tracks.append(await reaper.GetTrack(None, i))
            await reaper.GetSetMediaTrackInfo_String(tracks[i], "P_NAME", f"track {i}", True)
        item = await reaper.CreateNewMIDIItemInProj(tracks[3], 1.0, 2.0, False)
        take = await reaper.GetActiveTake(item)
        await reaper.MIDI_InsertNote(take, False, False, 0, 480, 0, 60, 100, False)
        volume = await reaper.GetTrackEnvelopeByChunkName(tracks[3], "<VOLENV2")
        # REAPER keeps an envelope in the undo state only once it is active.
        for name in ("ACTIVE", "VISIBLE"):
            assert (await reaper.GetSetEnvelopeInfo_String(volume, name, "1", True))[0]
        assert await reaper.InsertEnvelopePoint(volume, 0.5, 1.0, 0, 0.0, False, None)
        await reaper.Undo_EndBlock2(None, "create tracks", -1)

        for _ in range(5):
            assert await reaper.Undo_DoUndo2(None)
            with pytest.raises(Exception, match="no longer exists"):
                await reaper.GetTrackName(tracks[0])
            assert await reaper.Undo_DoRedo2(None)
            names = [(await reaper.GetTrackName(track))[1] for track in tracks]
            assert names == [f"track {i}" for i in range(6)]
            assert await reaper.GetMediaItemInfo_Value(item, "D_POSITION") == pytest.approx(1.0)
            assert (await reaper.MIDI_CountEvts(take))[1] == 1
            assert (await reaper.GetEnvelopeName(volume))[1] == "Volume"

    run(test)


def test_runs_concurrent_calls_together():
    async def test(reaper):
        versions = await asyncio.gather(*(reaper.GetAppVersion() for _ in range(100)))
        assert len(set(versions)) == 1

    run(test)


def test_takes_keyword_arguments_by_schema_name():
    async def test(reaper):
        await reaper.InsertTrackAtIndex(wantDefaults=True, idx=0)
        assert await reaper.GetTrack(trackidx=0) is not None

    run(test)


def test_rejects_a_function_it_does_not_serve():
    async def test(reaper):
        with pytest.raises(AttributeError):
            reaper.NoSuchFunction
        with pytest.raises(TypeError):
            reaper.GetTrack(None, 0, 1)

    run(test)


def test_a_batch_uses_handles_its_own_calls_return():
    async def test(reaper):
        batch = await reaper.batch()
        batch.attempt.InsertTrackAtIndex(0, True)
        track = batch.require.GetTrack(None, 0)
        item = batch.require.CreateNewMIDIItemInProj(track, 0.0, 1.0, False)
        batch.require.MIDI_InsertNote(batch.require.GetActiveTake(item), False, False, 0, 480, 0, 60, 100, False)
        batch.require.GetSetMediaTrackInfo_String(track, "P_NAME", "batched", True)
        assert await reaper.CountTracks(None) == 0
        await batch.run()
        assert await reaper.GetTrackName(await track) == (True, "batched")
        take = await reaper.GetActiveTake(await item)
        assert (await reaper.MIDI_CountEvts(take))[1] == 1
        with pytest.raises(Exception, match="already run"):
            await batch.run()

    run(test)


@pytest.mark.parametrize("failure", ["missing handle", "reported by REAPER", "wrong argument"])
def test_a_failed_batch_skips_the_rest_and_recovers(failure):
    async def test(reaper):
        batch = await reaper.batch()
        batch.attempt.InsertTrackAtIndex(0, True)
        match failure:
            case "missing handle":
                bad = batch.attempt.GetTrackName(batch.attempt.GetTrack(None, 99))
            case "reported by REAPER":
                bad = batch.require.TrackFX_AddByName(batch.require.GetTrack(None, 0), "no such effect", False, -1)
            case "wrong argument":
                bad = batch.attempt.GetTrackName(None)
        skipped = batch.attempt.InsertTrackAtIndex(0, True)
        cleanup = batch.cleanup.CountTracks(None)
        batch.recovery.DeleteTrack(batch.recovery.GetTrack(None, 0))
        with pytest.raises(Exception, match="TrackFX_AddByName" if failure == "reported by REAPER" else "GetTrackName"):
            await batch.run()
        with pytest.raises(Exception):
            await bad
        with pytest.raises(Exception, match="skipped"):
            await skipped
        assert await cleanup == 1
        assert await reaper.CountTracks(None) == 0

    run(test)


def test_a_batch_that_is_never_run_does_nothing():
    async def test(reaper):
        batch = await reaper.batch()
        batch.attempt.Undo_BeginBlock2(None)
        batch.attempt.InsertTrackAtIndex(0, True)

    run(test)

    async def check(reaper):
        before = await reaper.CountTracks(None)
        await reaper.Undo_BeginBlock2(None)
        await reaper.InsertTrackAtIndex(0, True)
        await reaper.Undo_EndBlock2(None, "undo still works", -1)
        assert before == 0 and await reaper.Undo_CanUndo2(None) == "undo still works"

    run(check)


def test_nothing_comes_between_the_calls_of_a_batch():
    async def test(reaper):
        async def read_while_others_write(api, run=None):
            """Sets the tempo once and reads it many times, while other calls keep changing it."""
            api.SetCurrentBPM(None, 200.0, False)
            tempos = []
            for _ in range(50):
                tempos.append(api.Master_GetTempo())
                reaper.SetCurrentBPM(None, 60.0, False)
                await asyncio.sleep(0)
            if run:
                await run()
            return {round(tempo) for tempo in await asyncio.gather(*tempos)}

        assert await read_while_others_write(reaper) != {200}  # the writes do get in between
        for _ in range(20):
            batch = await reaper.batch()
            assert await read_while_others_write(batch.attempt, batch.run) == {200}

    run(test)


def test_a_guarded_batch_runs_when_let_go_of():
    async def test(reaper):
        section, key = "reabridge-test", "guarded"

        async def guard(other, text, expected="yes"):
            batch = await other.batch()
            (await batch.expect(expected)).GetExtState(section, "needed")
            answer = batch.attempt.SetExtState(section, key, text, False)
            guarded = await batch.guard()
            with pytest.raises(capnp.KjException, match="guard"):
                await answer
            return guarded

        async def ran():
            await asyncio.sleep(0.3)
            return await reaper.GetExtState(section, key)

        await reaper.SetExtState(section, "needed", "yes", False)
        await reaper.SetExtState(section, key, "", False)
        guarded = await guard(reaper, "released")
        assert await ran() == ""
        guarded.release()
        assert await ran() == "released"

        async with raw.connect(HOST, PORT) as other:
            kept = await guard(other, "connection ended")
            assert await ran() == "released"
        assert await ran() == "connection ended"
        del kept

        (await guard(reaper, "not needed", expected="no")).release()
        assert await ran() == "connection ended"

    run(test)


def test_a_deferred_batch_waits_until_what_it_expects_holds():
    async def test(reaper):
        section, count = "reabridge-test", "deferred"
        await reaper.SetExtState(section, "ready", "", False)
        await reaper.SetExtState(section, count, "", False)

        async def defer(text):
            async with raw.connect(HOST, PORT) as other:  # it goes away before the batch runs
                batch = await other.batch()
                batch.check.CountTracks(None)
                (await batch.expect("yes")).GetExtState(section, "ready")
                answer = batch.attempt.SetExtState(section, count, text, False)
                await batch.defer()
                with pytest.raises(capnp.KjException, match="deferred"):
                    await answer

        await defer("ran")
        await asyncio.sleep(0.5)
        assert await reaper.GetExtState(section, count) == ""
        await reaper.SetExtState(section, "ready", "yes", False)
        await asyncio.sleep(0.5)
        assert await reaper.GetExtState(section, count) == "ran"

        await reaper.SetExtState(section, count, "once", False)
        await asyncio.sleep(0.5)
        assert await reaper.GetExtState(section, count) == "once"

        await defer("at once")
        assert await reaper.GetExtState(section, count) == "at once"

    run(test)


def test_a_deferred_batch_is_discarded_once_a_check_fails():
    async def test(reaper):
        section = "reabridge-test"
        await reaper.SetExtState(section, "ready", "", False)
        await reaper.SetExtState(section, "discarded", "", False)
        await reaper.InsertTrackAtIndex(0, False)
        track = await reaper.GetTrack(None, 0)
        batch = await reaper.batch()
        batch.check.CountTrackMediaItems(track)
        (await batch.expect("yes")).GetExtState(section, "ready")
        batch.attempt.SetExtState(section, "discarded", "ran", False)
        await batch.defer()
        bad = await reaper.batch()
        (await bad.expect("yes")).GetTrackGUID(None)
        await bad.defer()
        await reaper.DeleteTrack(track)
        await asyncio.sleep(0.5)
        await reaper.SetExtState(section, "ready", "yes", False)
        await asyncio.sleep(0.5)
        assert await reaper.GetExtState(section, "discarded") == ""

    run(test)


def test_a_batch_fails_when_what_was_read_has_changed():
    async def test(reaper):
        await reaper.InsertTrackAtIndex(0, False)
        track = await reaper.GetTrack(None, 0)
        for name in ("ReaEQ", "ReaComp"):
            assert await reaper.TrackFX_AddByName(track, name, False, -1) >= 0
        equalizer, compressor = [await reaper.TrackFX_GetFXGUID(track, i) for i in range(2)]
        assert equalizer.startswith("{") and equalizer != compressor
        assert await reaper.TrackFX_GetFXGUID(track, 2) is None

        async def delete_second(expected_guid):
            batch = await reaper.batch()
            batch.attempt.Undo_BeginBlock2(None)
            batch.cleanup.Undo_EndBlock2(None, "delete an effect", -1)
            batch.recovery.Undo_DoUndo2(None)
            (await batch.expect(None)).TrackFX_GetFXGUID(track, 2)
            (await batch.expect(expected_guid)).TrackFX_GetFXGUID(track, 1)
            batch.require.TrackFX_Delete(track, 1)
            await batch.run()

        last_step = await reaper.Undo_CanUndo2(None)
        # A change that is in no step of the undo history yet, which undoing the next would undo.
        await reaper.GetSetMediaTrackInfo_String(track, "P_NAME", "unrecorded", True)
        with pytest.raises(Exception, match="what was read earlier has changed"):
            await delete_second(equalizer)
        assert (await reaper.GetTrackName(track))[1] == "unrecorded"
        assert await reaper.Undo_CanUndo2(None) == last_step
        assert await reaper.TrackFX_GetCount(track) == 2
        await delete_second(compressor)
        assert await reaper.TrackFX_GetFXGUID(track, 0) == equalizer
        assert await reaper.TrackFX_GetCount(track) == 1

    run(test)


def test_takes_sizes(tmp_path, at_reaper):
    async def test(reaper):
        assert await reaper.RecursiveCreateDirectory(at_reaper(tmp_path / "a" / "b"), 0) > 0
        assert (tmp_path / "a" / "b").is_dir()
        (tmp_path / "file").touch()
        assert await reaper.RecursiveCreateDirectory(at_reaper(tmp_path / "file" / "a"), 0) == 0

    run(test)


def test_connections_of_a_thread_overlap_in_any_order():
    async def count(entered, leave):
        async with raw.connect(HOST, PORT) as reaper:
            entered.set()
            await leave.wait()
            return await reaper.CountTracks(None)

    async def main():
        first, second, leave_first, leave_second = (asyncio.Event() for _ in range(4))
        tasks = [asyncio.create_task(count(first, leave_first)), asyncio.create_task(count(second, leave_second))]
        await first.wait()
        await second.wait()
        leave_first.set()
        assert await tasks[0] >= 0
        leave_second.set()
        assert await tasks[1] >= 0

    asyncio.run(main())
    asyncio.run(main())


async def midi_take(reaper):
    await reaper.InsertTrackAtIndex(0, False)
    track = await reaper.GetTrack(None, 0)
    return await reaper.GetActiveTake(reaper.CreateNewMIDIItemInProj(track, 0.0, 4.0, False))


def test_reads_midi_events_as_bytes():
    async def test(reaper):
        take = await midi_take(reaper)
        await reaper.MIDI_InsertCC(take, False, True, 0.0, 0xB0, 2, 1, 0)  # a zero byte in the middle of things
        await reaper.MIDI_InsertTextSysexEvt(take, True, False, 480.0, -1, bytes([0x7E, 0x00, 0x09, 0x01]))
        assert await reaper.MIDI_GetEvt(take, 0) == (True, False, True, 0.0, bytes([0xB2, 1, 0]))
        assert await reaper.MIDI_GetTextSysexEvt(take, 0) == (True, True, False, 480.0, -1, bytes([0x7E, 0x00, 0x09, 0x01]))
        ok, *_, message = await reaper.MIDI_GetEvt(take, 1000)
        assert not ok and message == b""

        ok, events = await reaper.MIDI_GetAllEvts(take)
        assert ok
        offset, flag, length = struct.unpack_from("<ibi", events)
        assert (offset, flag, events[9 : 9 + length]) == (0, 2, bytes([0xB2, 1, 0]))
        await reaper.MIDI_DeleteCC(take, 0)
        assert await reaper.MIDI_SetAllEvts(take, events)
        assert await reaper.MIDI_GetAllEvts(take) == (True, events)

    run(test)


def test_finds_a_take_by_guid():
    async def test(reaper):
        take = await midi_take(reaper)
        _, guid = await reaper.GetSetMediaItemTakeInfo_String(take, "GUID", "", False)
        found = await reaper.GetMediaItemTakeByGUID(None, guid)
        assert (await reaper.GetSetMediaItemTakeInfo_String(found, "GUID", "", False))[1] == guid
        assert await reaper.GetMediaItemTakeByGUID(None, "{00000000-0000-0000-0000-000000000000}") is None

    run(test)


def steps(path):
    """A file of two channels, silent for 1 second, then at 0.5 and -0.25 for another."""
    with wave.open(str(path), "wb") as audio:
        audio.setparams((2, 2, 8000, 0, "NONE", ""))
        audio.writeframes(bytes(8000 * 4) + struct.pack("<hh", 16384, -8192) * 8000)


async def insert(reaper, path):
    await reaper.InsertTrackAtIndex(0, False)
    track = await reaper.GetTrack(None, 0)
    await reaper.SetOnlyTrackSelected(track)
    await reaper.SetEditCurPos(0, False, False)
    await reaper.InsertMedia(path, 0)
    return track, await reaper.GetActiveTake(reaper.GetTrackMediaItem(track, 0))


def test_reads_peaks(tmp_path, at_reaper):
    steps(tmp_path / "steps.wav")

    async def test(reaper):
        _, take = await insert(reaper, at_reaper(tmp_path / "steps.wav"))
        source = await reaper.GetMediaItemTake_Source(take)
        if await reaper.PCM_Source_BuildPeaks(source, 0):
            while await reaper.PCM_Source_BuildPeaks(source, 1):
                pass
            await reaper.PCM_Source_BuildPeaks(source, 2)
        answer, peaks = await reaper.PCM_Source_GetPeaks(source, 10.0, 1.2, 2, 5, 0)
        assert answer & 0xFFFFF == 5 and len(peaks) == 2 * 5 * 2
        assert peaks[:2] == pytest.approx([0.5, -0.25], abs=0.01)  # the first maximum of both channels
        _, with_extra = await reaper.GetMediaItemTake_Peaks(take, 10.0, 0.0, 2, 5, 115)
        assert len(with_extra) == 2 * 5 * 3

        for channels, samples in ((2, -1), (-2, -5), (2, 2**31 - 1), (2**22, 2**22)):
            with pytest.raises(capnp.KjException, match="out of range|too much"):
                await reaper.PCM_Source_GetPeaks(source, 10.0, 0.0, channels, samples, 0)

    run(test)


def test_reads_samples(tmp_path, at_reaper):
    steps(tmp_path / "steps.wav")

    async def test(reaper):
        track, take = await insert(reaper, at_reaper(tmp_path / "steps.wav"))
        of_take = await reaper.CreateTakeAudioAccessor(take)
        of_track = await reaper.CreateTrackAudioAccessor(track)
        for accessor in (of_take, of_track):
            assert await reaper.GetAudioAccessorEndTime(accessor) == pytest.approx(2)
            assert await reaper.GetAudioAccessorSamples(accessor, 8000, 2, 0.5, 4) == (1, [0.0] * 8)
            answer, samples = await reaper.GetAudioAccessorSamples(accessor, 8000, 2, 1.5, 4)
            assert answer == 1 and samples == pytest.approx([0.5, -0.25] * 4, abs=0.001)
            with pytest.raises(capnp.KjException, match="too much"):
                await reaper.GetAudioAccessorSamples(accessor, 8000, 64, 0, 2**20)

        await reaper.DestroyAudioAccessor(of_take)
        with pytest.raises(capnp.KjException, match="was destroyed"):
            await reaper.GetAudioAccessorEndTime(of_take)
        with pytest.raises(capnp.KjException, match="was destroyed"):
            await reaper.DestroyAudioAccessor(of_take)

        await reaper.DeleteTrack(track)
        with pytest.raises(capnp.KjException, match="no longer exists"):
            await reaper.GetAudioAccessorSamples(of_track, 8000, 2, 0.5, 4)

    run(test)
    run(test)  # what the first connection left behind was destroyed after the track it was made from


async def file_of(reaper, take):
    source = await reaper.GetMediaItemTake_Source(take)
    return None if source is None else os.path.basename((await reaper.GetMediaSourceFileName(source)).replace("\\", "/"))


def test_gives_a_source_to_a_take(tmp_path, at_reaper):
    for name in ("a.wav", "b.wav"):
        steps(tmp_path / name)

    async def test(reaper):
        await reaper.InsertTrackAtIndex(0, False)
        item = await reaper.AddMediaItemToTrack(await reaper.GetTrack(None, 0))
        take = await reaper.AddTakeToMediaItem(item)
        a = await reaper.PCM_Source_CreateFromFile(at_reaper(tmp_path / "a.wav"))
        assert await reaper.GetMediaSourceLength(a) == (2.0, False)  # before it is in the project
        assert await reaper.SetMediaItemTake_Source(take, a)
        assert await file_of(reaper, take) == "a.wav"
        with pytest.raises(capnp.KjException, match="REAPER destroys this object itself"):
            await reaper.PCM_Source_Destroy(a)

        b = await reaper.PCM_Source_CreateFromFileEx(at_reaper(tmp_path / "b.wav"), True)
        assert await reaper.SetMediaItemTake_Source(take, b)
        assert await file_of(reaper, take) == "b.wav"
        with pytest.raises(capnp.KjException, match="no longer exists"):
            await reaper.GetMediaSourceLength(a)

        # A source a take has already is copied, so no two takes share one.
        assert await reaper.SetMediaItemTake_Source(take, b)
        assert await file_of(reaper, take) == "b.wav"
        other = await reaper.AddTakeToMediaItem(item)
        assert await reaper.SetMediaItemTake_Source(other, reaper.GetMediaItemTake_Source(take))
        await reaper.DeleteTrack(reaper.GetTrack(None, 0))

    run(test)


def test_destroys_a_source_once(tmp_path, at_reaper):
    steps(tmp_path / "steps.wav")

    async def test(reaper):
        source = await reaper.PCM_Source_CreateFromFile(at_reaper(tmp_path / "steps.wav"))
        await reaper.PCM_Source_Destroy(source)
        for function in (reaper.PCM_Source_Destroy, reaper.GetMediaSourceLength):
            with pytest.raises(capnp.KjException, match="was destroyed"):
                await function(source)
        # REAPER makes a source of a file that does not exist, too.
        missing = await reaper.PCM_Source_CreateFromFile(at_reaper(tmp_path / "missing.wav"))
        assert (await reaper.GetMediaSourceLength(missing))[0] == 0
        await reaper.PCM_Source_CreateFromType("MIDI")  # let go of at once

    run(test)


def test_follows_markers_and_regions():
    async def test(reaper):
        for _ in range(await reaper.GetNumRegionsOrMarkers(None)):
            await reaper.DeleteProjectMarkerByIndex(None, 0)

        async def value(marker, name):
            return await reaper.GetRegionOrMarkerInfo_Value(None, marker, name)

        async def name_of(marker):
            return (await reaper.GetSetRegionOrMarkerInfo_String(None, marker, "P_NAME", "", False))[1]

        await reaper.Undo_BeginBlock2(None)
        verse = await reaper.AddRegionOrMarker(None, True, 4.0, 8.0, "verse", -1, 0)
        drop = await reaper.AddRegionOrMarker(None, False, 6.0, 0.0, "drop", -1, 0)
        await reaper.Undo_EndBlock2(None, "add", -1)
        assert [await value(verse, n) for n in ("B_ISREGION", "D_STARTPOS", "D_ENDPOS")] == [1, 4, 8]
        assert [await value(drop, n) for n in ("B_ISREGION", "D_STARTPOS")] == [0, 6]

        for i in range(40):  # in front of both, so that their indices change
            await reaper.AddRegionOrMarker(None, False, i / 100, 0.0, "", -1, 0)
        await reaper.SetRegionOrMarkerInfo_Value(None, verse, "D_STARTPOS", 5.0)
        await reaper.GetSetRegionOrMarkerInfo_String(None, verse, "P_NAME", "chorus", True)
        assert (await name_of(verse), await value(verse, "D_STARTPOS")) == ("chorus", 5)
        assert await name_of(drop) == "drop"

        _, guid = await reaper.GetSetRegionOrMarkerInfo_String(None, verse, "GUID", "", False)
        assert await name_of(await reaper.GetRegionOrMarker(None, -1, guid)) == "chorus"
        assert await reaper.GetRegionOrMarker(None, 1000, "") is None

        await reaper.Undo_DoUndo2(None)
        with pytest.raises(capnp.KjException, match="no longer exists"):
            await name_of(verse)
        await reaper.Undo_DoRedo2(None)
        assert (await name_of(verse), await name_of(drop)) == ("verse", "drop")

        await reaper.DeleteProjectMarkerByIndex(None, int(await value(drop, "I_INDEX")))
        await reaper.AddRegionOrMarker(None, False, 6.0, 0.0, "other", -1, 0)  # may take the place of the deleted one
        with pytest.raises(capnp.KjException, match="no longer exists"):
            await name_of(drop)

    run(test)


def test_works_a_midi_editor():
    async def test(reaper):
        take = await midi_take(reaper)
        await reaper.SelectAllMediaItems(None, False)
        await reaper.SetMediaItemSelected(reaper.GetMediaItemTake_Item(take), True)
        await reaper.Main_OnCommand(40153, 0)  # Item: Open in built-in MIDI editor
        editor = await reaper.MIDIEditor_GetActive()
        assert await reaper.MIDIEditor_GetMode(editor) == 0
        _, guid = await reaper.GetSetMediaItemTakeInfo_String(take, "GUID", "", False)
        for shown in (await reaper.MIDIEditor_GetTake(editor), await reaper.MIDIEditor_EnumTakes(editor, 0, True)):
            assert (await reaper.GetSetMediaItemTakeInfo_String(shown, "GUID", "", False))[1] == guid
        assert await reaper.MIDIEditor_SetSetting_int(editor, "active_note_row", 64)
        assert await reaper.MIDIEditor_GetSetting_int(editor, "active_note_row") == 64
        await reaper.MIDIEditor_OnCommand(editor, 40042)  # View: Go to start of file
        await reaper.MIDIEditor_OnCommand(editor, 2)  # File: Close window
        with pytest.raises(capnp.KjException, match="no longer exists"):
            await reaper.MIDIEditor_GetMode(editor)
        assert await reaper.MIDIEditor_GetActive() is None

    run(test)


def test_lists_actions():
    async def test(reaper):
        main = await reaper.SectionFromUniqueID(0)
        calls = [reaper.kbd_enumerateActions(main, i) for i in range(10000)]  # sent together, as each wait takes a while
        actions = {number: name for number, name in [await call for call in calls] if number}
        assert len(actions) > 1000
        assert actions[40044] == "Transport: Play/stop" == await reaper.kbd_getTextFromCmd(40044, main)
        assert await reaper.CountActionShortcuts(main, 40044) >= 1
        assert await reaper.GetActionShortcutDesc(main, 40044, 0) == (True, "Space")
        assert not await reaper.DeleteActionShortcut(main, 40044, 1000)
        assert await reaper.SectionFromUniqueID(123456789) is None

    run(test)
