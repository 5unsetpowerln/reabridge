"""Tests against a running REAPER with the plug-in loaded (`mise run test` starts one)."""

import asyncio
import os

import pytest

import reabridge

HOST = os.environ.get("REABRIDGE_HOST", reabridge.client.DEFAULT_HOST)
PORT = int(os.environ.get("REABRIDGE_PORT", reabridge.client.DEFAULT_PORT))


def run(test):
    """Runs test(reaper) on a fresh connection to a project without tracks."""

    async def main():
        async with reabridge.connect(HOST, PORT) as reaper:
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
        assert isinstance(track, reabridge.Handle) and track.kind == "MediaTrack"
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
