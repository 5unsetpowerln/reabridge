"""Work on REAPER projects from Python through the reabridge plug-in.

    async with reabridge.connect("/songs/melody/melody.rpp", create=True) as project:
        async with project.edit("add a melody") as edit:
            track = edit.add_track("melody")
            edit.add_effect(track, "ReaSynth")
            edit.add_midi_item(track, start=0, length=4, notes=[Note(0, 1, 60), Note(1, 1, 64)])
        await project.save()

A project changes only through edits, and each edit is one step of REAPER's undo history: it
happens as a whole or not at all. Objects stand for the same track, item or effect however the
project changes around them, and using one that was deleted is an error. All times and lengths are
in quarter notes.

Some limits: an edit holds up REAPER's window while it runs, for several seconds with 10000 notes. When
one fails after it has begun, undoing it also undoes changes that REAPER had not put into its undo
history yet. After a project was closed and opened again, read its tracks again.

What this package cannot do yet may be possible with reabridge.raw, REAPER's C API as it is,
which offers none of these guarantees.
"""

from . import raw
from .automation import Point
from .edit import Edit
from .project import AudioItem, Effect, Item, MasterTrack, MidiItem, Project, Track, connect
from .render import Solo
from .sends import Send
from .values import Audio, Controller, EffectParameter, EffectState, Error, Fade, ItemState, Note, Tempo, TrackState, Transport

__all__ = [
    "Audio",
    "AudioItem",
    "Controller",
    "Edit",
    "Effect",
    "EffectParameter",
    "EffectState",
    "Error",
    "Fade",
    "Item",
    "ItemState",
    "MasterTrack",
    "MidiItem",
    "Note",
    "Point",
    "Project",
    "Send",
    "Solo",
    "Tempo",
    "Track",
    "TrackState",
    "Transport",
    "connect",
    "raw",
]
