"""What a track sends to others."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .values import SILENCE, check_integer, check_number, check_volume, to_db

if TYPE_CHECKING:
    from . import raw
    from .project import Project, Track

MAX_CHANNELS = 128
NO_MIDI = 31  # in the low 5 bits of I_MIDIFLAGS
TAPS = {0: "post-fader", 1: "pre-fx", 2: "pre-fader", 3: "pre-fader", 8: "pre-receive"}  # 2 is an older form of 3
TAP_MODES = {tap: mode for mode, tap in TAPS.items()}
KEYS = ("D_VOL", "D_PAN", "B_MUTE", "I_SENDMODE", "I_SRCCHAN", "I_DSTCHAN", "I_MIDIFLAGS")


@dataclass(frozen=True)
class Send:
    """What a track sends to another one.

    The sound is taken from as many channels as channels says, from from_channel on, and arrives
    from to_channel on. One channel arrives in two, and with none only MIDI is sent.
    """

    to: Track
    volume_db: float = 0.0
    pan: float = 0.0
    muted: bool = False
    from_channel: int = 1
    to_channel: int = 1
    channels: int = 2  # 0, 1 or an even number
    tap: str = "post-fader"  # where the sound is taken: or "pre-fader", after the effects, "pre-fx" or "pre-receive"
    midi: bool = True  # whether MIDI is sent too
    _index: int | None = field(default=None, repr=False, compare=False)  # of the send this was read from

    def __post_init__(self) -> None:
        check_volume(self.volume_db)
        check_number("pan", self.pan, -1.0, 1.0)
        check_integer("channels", self.channels, 0, MAX_CHANNELS)
        if self.channels > 1 and self.channels % 2:
            raise ValueError(f"channels must be 0, 1 or an even number, not {self.channels}")
        check_integer("from_channel", self.from_channel, 1, MAX_CHANNELS + 1 - max(1, self.channels))
        check_integer("to_channel", self.to_channel, 1, MAX_CHANNELS + 1 - max(2, self.channels))
        if self.tap not in TAP_MODES:
            raise ValueError(f"tap must be one of {list(TAP_MODES)}, not {self.tap!r}")

    @property
    def last_from(self) -> int:
        """The last channel it takes of the track."""
        return self.from_channel + self.channels - 1 if self.channels else 0

    @property
    def last_to(self) -> int:
        """The last channel it arrives in."""
        return self.to_channel + max(2, self.channels) - 1 if self.channels else 0

    def encode(self) -> dict[str, float]:
        """The values REAPER holds for this."""
        width = {0: 0, 1: 1, 2: 0}.get(self.channels, self.channels // 2)
        return {
            "D_VOL": 0.0 if self.volume_db == SILENCE else 10 ** (self.volume_db / 20),
            "D_PAN": float(self.pan),
            "B_MUTE": float(bool(self.muted)),
            "I_SENDMODE": float(TAP_MODES[self.tap]),
            "I_SRCCHAN": float(width << 10 | self.from_channel - 1) if self.channels else -1.0,
            "I_DSTCHAN": float(self.to_channel - 1),
            "I_MIDIFLAGS": 0.0 if self.midi else float(NO_MIDI),
        }


@dataclass(frozen=True)
class SendInReaper:
    send: Send
    values: dict[str, float]

    def changes_to(self, send: Send) -> dict[str, float]:
        """What to set to make this the given one, keeping what a Send does not tell."""
        before = self.send.encode()
        changes = {key: value for key, value in send.encode().items() if value != before[key]}
        for key, mask in (("I_DSTCHAN", 1023), ("I_MIDIFLAGS", NO_MIDI)):
            if key in changes:
                changes[key] = float(int(self.values[key]) & ~mask | int(changes[key]))
        return changes


@dataclass(frozen=True)
class Routing:
    """Where the sound of a track goes."""

    track: Track
    main_send: bool
    sends: list[SendInReaper]
    names: list[tuple[int, str]]  # what GetTrackSendName answers for each index, up to one after the last


def _decode(to: Track, values: dict[str, float], index: int) -> Send:
    """A send as it is in REAPER, which may hold values a new one may not."""
    source = int(values["I_SRCCHAN"])
    width = source >> 10
    send = object.__new__(Send)
    for name, value in {
        "to": to,
        "volume_db": to_db(values["D_VOL"]),
        "pan": values["D_PAN"],
        "muted": bool(values["B_MUTE"]),
        "from_channel": 1 if source < 0 else (source & 1023) + 1,
        "to_channel": (int(values["I_DSTCHAN"]) & 1023) + 1,
        "channels": 0 if source < 0 else {0: 2, 1: 1}.get(width, 2 * width),
        "tap": TAPS.get(int(values["I_SENDMODE"]), "post-fader"),
        "midi": int(values["I_MIDIFLAGS"]) & NO_MIDI != NO_MIDI,
        "_index": index,
    }.items():
        object.__setattr__(send, name, value)
    return send


async def read_routing(project: Project) -> list[Routing]:
    """Where all tracks of the project send to, from top to bottom, all from the same moment.

    REAPER tells the other end of a send only as a number that stands for the track. A track that
    receives anything tells its own.
    """
    from .project import _Changed, _retry

    async def attempt() -> list[Routing]:
        tracks = await project.tracks()
        handles = [track._existing() for track in tracks]

        def count(r: raw.Reaper, _: raw.Call) -> list[raw.Call]:
            return [r.GetTrackNumSends(handle, category) for handle in handles for category in (0, 1, -1)]

        counts = await project._read(count)

        def record(r: raw.Reaper, handle: raw.Call) -> list[raw.Call]:
            calls = count(r, handle)
            for i, track in enumerate(handles):
                sends, outputs, receives = counts[3 * i : 3 * i + 3]
                calls.append(r.GetMediaTrackInfo_Value(track, "B_MAINSEND"))
                calls += [r.GetTrackSendInfo_Value(track, -1, 0, "P_DESTTRACK")] if receives else []
                calls += [r.GetTrackSendInfo_Value(track, 0, n, key) for n in range(sends) for key in ("P_DESTTRACK", *KEYS)]
                calls += [r.GetTrackSendName(track, outputs + n) for n in range(sends + 1)]
            return calls

        answers = await project._read(record)
        if answers[: len(counts)] != counts:
            raise _Changed
        rest = iter(answers[len(counts) :])
        known: dict[float, Track] = {}
        found = []
        for i, track in enumerate(tracks):
            sends, outputs, receives = counts[3 * i : 3 * i + 3]
            main_send = bool(next(rest))
            if receives:
                known[next(rest)] = track
            values = [{key: next(rest) for key in ("P_DESTTRACK", *KEYS)} for _ in range(sends)]
            names = [(outputs + n, next(rest)[1]) for n in range(sends + 1)]
            found.append((track, main_send, values, names))
        if any(each["P_DESTTRACK"] not in known for _, _, values, _ in found for each in values):
            raise _Changed
        return [
            Routing(
                track,
                main_send,
                [SendInReaper(_decode(known[each["P_DESTTRACK"]], each, n), each) for n, each in enumerate(values)],
                names,
            )
            for track, main_send, values, names in found
        ]

    return await _retry(attempt)
