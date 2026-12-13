"""The order of a project's tracks, and which folders they are in."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .values import Error

if TYPE_CHECKING:
    from .project import Track


@dataclass(frozen=True)
class Place:
    """Where a track goes: "before" or "after" another one, in the same folder as that, or "into" it, at the end."""

    side: str
    track: Track


def place_of(before: Track | None, after: Track | None, into: Track | None) -> Place | None:
    given = [Place(side, track) for side, track in (("before", before), ("after", after), ("into", into)) if track is not None]
    if len(given) > 1:
        raise ValueError("give only one of before, after and into")
    return given[0] if given else None


class Layout:
    """The tracks from top to bottom, each with the number of folders it is in.

    To REAPER a folder is a track that says it begins one, and the last track in it says how many
    folders end there. Adding, moving and deleting tracks can break that. So this follows where the
    tracks go, and tells in the end what each of them has to say.
    """

    def __init__(self, tracks: list[Track], depths: list[int]):
        self.tracks = list(tracks)
        self.levels: list[int] = []
        level = 0
        for depth in depths:
            self.levels.append(level)
            level = max(0, level + depth)

    def index(self, track: Track) -> int:
        if track not in self.tracks:
            raise Error(f"{track!r} no longer exists")
        return self.tracks.index(track)

    def end(self, index: int) -> int:
        """The index after a track and what is in it."""
        end = index + 1
        while end < len(self.tracks) and self.levels[end] > self.levels[index]:
            end += 1
        return end

    def folder(self, track: Track) -> Track | None:
        index = self.index(track)
        return next((self.tracks[i] for i in reversed(range(index)) if self.levels[i] < self.levels[index]), None)

    def _target(self, place: Place | None) -> tuple[int, int]:
        if place is None:
            return len(self.tracks), 0
        index = self.index(place.track)
        level = self.levels[index]
        if place.side == "before":
            return index, level
        return self.end(index), level + (place.side == "into")

    def insert(self, track: Track, place: Place | None) -> int:
        """Returns the index to insert at."""
        index, level = self._target(place)
        self.tracks.insert(index, track)
        self.levels.insert(index, level)
        return index

    def move(self, track: Track, place: Place) -> tuple[list[Track], int]:
        """Returns the tracks to move, and the index of the one they go above. They move even when that is where they are."""
        start = self.index(track)
        end = self.end(start)
        moved, levels = self.tracks[start:end], self.levels[start:end]
        if place.track in moved:
            raise ValueError(f"{track!r} cannot be moved to a place in or next to itself")
        index, level = self._target(place)
        for values, block in ((self.tracks, moved), (self.levels, [level + each - levels[0] for each in levels])):
            del values[start:end]
            at = index if index <= start else index - (end - start)
            values[at:at] = block
        return moved, index

    def remove(self, track: Track) -> None:
        """What is in the track stays, in the folder the track was in."""
        index = self.index(track)
        for i in range(index + 1, self.end(index)):
            self.levels[i] -= 1
        del self.tracks[index], self.levels[index]

    def depths(self) -> list[int]:
        """What REAPER calls the folder depth of each track."""
        return [following - level for level, following in zip(self.levels, [*self.levels[1:], 0])]
