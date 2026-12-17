# reabridge for Python

Works on REAPER projects through the reabridge plug-in, with asyncio.

```python
import asyncio
from dataclasses import replace

import reabridge
from reabridge import Note, Tempo

async def main():
    async with reabridge.connect("/songs/melody/melody.rpp", create=True) as project:
        async with project.edit("add a melody") as edit:
            edit.set_tempo(Tempo(96))
            track = edit.add_track("melody")
            edit.add_effect(track, "ReaSynth")
            item = edit.add_midi_item(track, start=0, length=4, notes=[Note(0, 1, 60), Note(1, 1, 64)])

        async with project.edit("an octave up, and softer") as edit:
            edit.change_notes(item, lambda notes: [replace(n, pitch=n.pitch + 12) for n in notes])
            edit.set_track(track, volume_db=-6)

        for track in await project.tracks():
            print(await track.read(), await track.items(), await track.effects())
        await project.save()
        await project.render("/songs/melody/melody.wav")

asyncio.run(main())
```

What REAPER's window keeps the user from getting wrong, this package keeps programs from too:

- **A project changes only in an edit.** An edit is one step of the undo history, and happens as a
  whole or not at all: when a change fails, when the block raises an exception, or when the program
  dies. Nothing the user does in REAPER comes in between.
- **Objects stand for what they are, not where they are.** A `Track`, `Item` or `Effect` stays the
  same one when others are added, moved, undone or redone. Using a deleted one raises `Error`.
- **A project is its file.** It is found by its path at every step, so it does not matter which tab
  is in front, and another file opened in its tab is never touched. Saving to a new path refuses to
  overwrite a file, and so does rendering unless it is told to.
- **Values are checked when they are made.** There is no `Note` with pitch 128.
- **Changes made elsewhere are not overwritten unseen.** `change_notes` and `change_state` give what is
  there when the edit is done, and start over if it changes at that moment.

Mistakes of meaning, such as removing the wrong track, are possible as they are in REAPER, and
`project.undo()` takes them back.

Times and lengths are in quarter notes, except for places in an audio file. Reading gives values of
one moment (`await track.read()`); read again to see later changes. The docstrings of `Project`,
`Track`, `MidiItem`, `AudioItem`, `Effect` and `Edit` say the rest.

`edit.move_track()` moves a track before or after another one, or into a folder, with all that is in it.
A folder is a track that others are in, so moving one into a track makes that a folder, and
`Track.folder()` tells the one a track is in. REAPER moves tracks only in the project in front, so
elsewhere this raises `Error`; adding and removing tracks works in any.

`Track.sends()` gives what a track sends to others as values, `Send(to, volume_db, from_channel, ...)`, and
`edit.change_sends()` replaces them as `change_notes` does the notes. A send added there plays along with the
track's own way to its folder or the master, which `edit.set_track(track, main_send=False)` closes. An
instrument with several outputs needs as many channels on its track, `edit.set_track(track, channels=4)`,
and then `Send(kick, from_channel=3)` takes its second pair. Sends that would lead sound back to where it
came from are refused.

`edit.freeze(track)` replaces the items and effects of a track by a recording of them, so that they
take no CPU, and `edit.unfreeze(track)` brings them back as they were; `TrackState.frozen` tells which it
is. Volume, pan and sends still apply. Freezing a folder takes in the tracks in it. Like moving tracks
it needs the project in front, and an edit that freezes does nothing else. REAPER plays the track through
for it, which takes a while and holds up its window, and closes the windows of the effects: do it while
the user is not working in one.

`edit.change_controllers()` writes what moves during a note: `Controller(start, kind, value)` is a value
of a numbered controller, of the pitch bend or of the pressure, and its `shape` says how it goes on to the
next one. How far a full bend goes is set in the instrument. `MidiItem.controllers()` reads them.

`edit.change_automation()` writes what moves in time over the project: the volume, pan or mute of a track,
or a parameter of an effect, as `Point(position, value)`s with the shape of the way to the next one.
`Track.automation("volume")` and `Effect.automation("Wet")` read them.

`edit.add_audio_item(track, Audio("/music/crash.wav"), start=60)` places an audio file. `Audio` tells from
where in the file it plays, how fast, how loud and whether backwards: with `start_seconds=2.5,
reversed=True` the sound up to 2.5 seconds is heard from its end. `AudioItem.audio()` reads this from an
item, and `edit.set_audio()` changes it. `project.master()` is the master track,
whose volume `edit.set_track()` changes like that of others.

`Effect.state()` gives all settings of a VST, CLAP or JS effect as bytes, also those that are no
parameters, and `edit.set_state()` puts them back, or into another effect of the same kind. A program
that understands the bytes can change them with `edit.change_state()`. The effect has taken the state
when the edit is done. Some take one only when they next process sound; those that process none at that
moment, such as with the audio device closed, are loaded again, which closes their windows. A JS effect
always is. `undo()`
and `redo()` open a closed audio device for a moment for the same reason. Where REAPER has none, such
an effect gives the state from before until the project is next played or rendered.

An edit can set up the effects it adds: parameters, states and automation are written once the effects
are there, as a part of the same step of the undo history.

Effects take parameters late too, so an edit with `edit.set_parameter()` waits about half a second for
them, however many it sets: set those that belong together in one edit. Where REAPER has no audio device,
undoing such an edit may not bring the old values back.

`project.render()` saves a copy in the folder `reabridge` of REAPER's resource directory, and starts another
REAPER that renders the copy and ends. The one in use keeps its windows and goes on working. The other
one loads the effects first, which takes some seconds with large instruments, and needs the memory for
them again. It waits two more seconds before it starts, as some effects are not ready when they are loaded.

Render everything that is needed at one time in one call, so that the effects are loaded only once:

```python
await project.render(
    "/songs/check/mix.wav",
    Solo("/songs/check/guitar.wav", guitar),  # this track alone, through its folders and the master
    Solo("/songs/check/drums.wav", kick, snare),
    start=96,  # quarter notes, as everywhere
    end=160,
    overwrite=True,  # the files of the last check
)
```

A note held over the start is played from there, but the echoes of what came before it are missing. A file
that holds nothing but silence raises `Error` once all are rendered, as an instrument may have failed to
play; `allow_silence=True` is for when silence may be right.

Some instruments have several versions of each hit and play them in turn, such as MODO DRUM. They begin with
the first whenever they are loaded, so rendering again gives the same sound. `project.render(first, second,
third)` loads them once and renders to each file in turn, and they go on with the next version.

`connect(apart=True)` starts another REAPER too, and gives a new project in it, or with a path the project
saved there. Try instruments and large changes there: a crash does not take the project of the user with
it, and nothing appears in front of them.

```python
async with reabridge.connect(apart=True) as trial:
    async with trial.edit("try a state") as edit:
        track = edit.add_track("drums")
        edit.add_midi_item(track, start=0, length=4, notes=[Note(0, 1, 38)])
        edit.set_state(edit.add_effect(track, "MODO DRUM"), await effect.state())
    await trial.render("/songs/trial/snare.wav")
```

It has the effects and settings of the REAPER connected to, but no sound device, MIDI devices or control
surfaces. It ends with the connection, without saving. Its plug-in listens on a port of its own between
20000 and 31999, which a firewall must let through when REAPER runs on another machine; `render()` needs
that as well. On Windows its windows stay out of sight, on a desktop of their own; when one of them waits
for an answer, the call fails after a minute and tells what it says.

`connect(path)` opens the project in a new tab unless it is open already, and `connect()` takes the
one in front. Several can be open at once. Paths are absolute, on the machine REAPER runs on.

Limits: when REAPER shows an error, such as for a file that is not a project or cannot be written,
the call waits until someone closes it. After a project was closed and opened again, read its
tracks again. The parameters of an effect can be set only
in an edit after the one that adds it. When an edit fails after it has begun, undoing it also
undoes changes that REAPER had not put into its undo history yet. An edit holds up REAPER's window
while it runs, for several seconds with 10000 notes.

## reabridge.raw

`reabridge.raw` is an asyncio client of the reabridge plug-in. Every function of REAPER's API that the plug-in serves
is a method of the connection, under its C name, taking the parameters the C function reads in the
same order.

```python
import asyncio
from reabridge import raw

async def main():
    async with raw.connect() as reaper:  # 127.0.0.1:47800
        await reaper.InsertTrackAtIndex(0, True)
        track = await reaper.GetTrack(None, 0)
        await reaper.GetSetMediaTrackInfo_String(track, "P_NAME", "drums", True)
        print(await reaper.GetTrackName(track))  # (True, 'drums')

asyncio.run(main())
```

- A call answers with the return value, followed by the values of the output parameters as a
  tuple when there are any (`GetTrackUIVolPan(track)` answers `(ok, volume, pan)`).
- Projects, tracks, items, takes and envelopes are `raw.Handle`s. `None` stands for a null
  pointer: the current project, or an optional parameter left out.
- Keyword arguments use the schema's parameter names (`GetTrack(trackidx=0)`); see
  `src/reabridge/raw/reaper.capnp`.
- Calls are sent as soon as they are made. Each costs one wake-up of REAPER's main thread (about
  10 ms on Linux) when awaited one by one, so send independent calls together, with
  `asyncio.gather` or by awaiting later. A call that returns a handle can be passed to another call
  before its answer arrives, and both go in one round trip.
- `await reaper.batch()` records calls and runs them together, so that nothing happens in between:

  ```python
  batch = await reaper.batch()
  batch.attempt.Undo_BeginBlock2(None)
  batch.attempt.InsertTrackAtIndex(0, True)
  track = batch.require.GetTrack(None, 0)
  batch.require.GetSetMediaTrackInfo_String(track, "P_NAME", "drums", True)
  batch.cleanup.Undo_EndBlock2(None, "add drums", -1)
  await batch.run()
  ```

  See `raw.Batch` for `check`, `expect`, `attempt`, `require`, `cleanup` and `recovery`.
