"""The values read from a project and written to it, which cannot hold what REAPER would not accept."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import capnp

SILENCE = -math.inf


class Error(Exception):
    """REAPER could not do what was asked, or the connection to it is lost.

    The project is as it was. Files are not: what a call wrote before it failed stays.
    """


def error_from(exception: capnp.KjException) -> Error:
    """The plug-in's own words, without what Cap'n Proto adds around them."""
    message = str(exception).partition("\nstack:")[0]
    if "disconnected: " in message:
        return Error("the connection to REAPER is closed")
    return Error(message.rpartition("remote exception: ")[2])


def is_outdated(exception: capnp.KjException) -> bool:
    """Whether a batch did nothing because an expectation of it was not met."""
    return "what was read earlier has changed" in str(exception)


def check_number(name: str, value: float, low: float, high: float = math.inf) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number, not {value!r}")
    if not (math.isfinite(value) and low <= value <= high):
        raise ValueError(f"{name} must be between {low} and {high}, not {value}")
    return float(value)


def check_integer(name: str, value: int, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer, not {value!r}")
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}, not {value}")
    return value


def check_length(name: str, value: float) -> float:
    if check_number(name, value, 0.0) == 0.0:
        raise ValueError(f"{name} must be longer than 0")
    return float(value)


def check_text(name: str, value: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string, not {value!r}")
    if any(ord(c) < 32 for c in value):
        raise ValueError(f"{name} must be one line without control characters, not {value!r}")
    return value


def to_db(gain: float) -> float:
    """Of a gain that is negative when it turns the polarity."""
    return 20 * math.log10(abs(gain)) if gain else SILENCE


def to_gain(volume_db: float) -> float:
    return 0.0 if volume_db == SILENCE else 10 ** (volume_db / 20)


def check_color(color: str) -> tuple[int, int, int] | None:
    if check_text("color", color) == "default":
        return None
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise ValueError(f"color must be like '#ff8000', or 'default', not {color!r}")
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def check_volume(value: float) -> float:
    return value if value == SILENCE else check_number("volume_db", value, -150.0, 12.0)


@dataclass(frozen=True, order=True)
class Note:
    """A note. start is counted from the start of its item."""

    start: float
    length: float
    pitch: int  # 60 is middle C
    velocity: int = 100
    channel: int = 1
    muted: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", check_number("start", self.start, 0.0))
        object.__setattr__(self, "length", check_length("length", self.length))
        check_integer("pitch", self.pitch, 0, 127)
        check_integer("velocity", self.velocity, 1, 127)
        check_integer("channel", self.channel, 1, 16)


# How a value goes on to that of the next one, and what REAPER calls that in envelopes and in MIDI
SHAPES = {"linear": (0, 1), "hold": (1, 0), "slow start and end": (2, 2), "fast start": (3, 3), "fast end": (4, 4), "bezier": (5, 5)}


def check_shape(shape: str, tension: float) -> None:
    if shape not in SHAPES:
        raise ValueError(f"shape must be one of {list(SHAPES)}, not {shape!r}")
    if check_number("tension", tension, -1.0, 1.0) and shape != "bezier":
        raise ValueError(f"only the shape 'bezier' has a tension, not {shape!r}")


@dataclass(frozen=True)
class Controller:
    """A value of a controller from a moment on. start is counted from the start of its item.

    kind is the number of a controller, such as 1 for the modulation wheel, 11 for expression and
    64 for the sustain pedal, with a value from 0 to 127. Or it is "pressure", also from 0 to 127, or
    "pitch bend", from -8192 over 0, no bend, to 8191. How far that bends is set in the instrument,
    and is two semitones in most. A value applies to the channel until the next one, also after
    the item: go back to 0 at the end of a bend.

    shape is how the value goes on to the next one of its kind: "hold" until there, "linear", "slow
    start and end", "fast start", "fast end", or "bezier" with a tension from -1 to 1.
    """

    start: float
    kind: int | str
    value: int
    channel: int = 1
    shape: str = "hold"
    tension: float = 0.0
    muted: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", check_number("start", self.start, 0.0))
        if self.kind == "pitch bend":
            check_integer("value", self.value, -8192, 8191)
        else:
            if self.kind != "pressure":
                if isinstance(self.kind, str):
                    raise ValueError(f"kind must be a number, 'pitch bend' or 'pressure', not {self.kind!r}")
                check_integer("kind", self.kind, 0, 119)
            check_integer("value", self.value, 0, 127)
        check_integer("channel", self.channel, 1, 16)
        check_shape(self.shape, self.tension)

    def encode(self) -> tuple[int, int, int]:
        """The MIDI message, without the channel."""
        if self.kind == "pitch bend":
            return 0xE0, self.value + 8192 & 127, self.value + 8192 >> 7
        return (0xD0, self.value, 0) if self.kind == "pressure" else (0xB0, self.kind, self.value)


@dataclass(frozen=True)
class Tempo:
    """Quarter notes per minute, and the time signature."""

    bpm: float
    numerator: int = 4
    denominator: int = 4

    def __post_init__(self) -> None:
        check_number("bpm", self.bpm, 1.0, 960.0)
        check_integer("numerator", self.numerator, 1, 255)
        if check_integer("denominator", self.denominator, 1, 64).bit_count() != 1:
            raise ValueError(f"denominator must be a power of two, not {self.denominator}")


@dataclass(frozen=True)
class Transport:
    """Whether a project plays, and where, in quarter notes from its start."""

    playing: bool  # also while it records
    paused: bool
    recording: bool
    position: float  # where it plays, or the edit cursor when it is stopped
    cursor: float  # the edit cursor


@dataclass(frozen=True)
class TrackState:
    name: str
    volume_db: float  # SILENCE (-inf) when the fader is all the way down
    pan: float  # -1 is left, 1 is right
    muted: bool
    soloed: bool
    color: str  # such as "#ff8000", or "default"
    polarity_inverted: bool
    channels: int
    main_send: bool  # whether its sound goes to the folder it is in, or to the master track outside of one
    frozen: bool  # whether it plays a recording of its items and effects, as edit.freeze() makes it


# The shape and curve REAPER holds for each, fading in and fading out. They were measured: REAPER
# gives the same pair a curve backwards in time in a fade out only for some shapes.
FADE_SHAPES = {
    "linear": ((0, 0.0), (0, 0.0)),
    "fast start": ((1, 0.0), (1, 0.0)),  # 1 - (1 - x)^2
    "fast end": ((2, 1.0), (2, -1.0)),  # x^2
    "steep fast start": ((3, -1.0), (4, 1.0)),
    "steep fast end": ((4, 1.0), (3, -1.0)),
    "slow start and end": ((5, 0.0), (5, 0.0)),  # 3x^2 - 2x^3
    "steep slow start and end": ((6, 0.0), (6, 0.0)),
}


@dataclass(frozen=True)
class Fade:
    """How an item fades in from its start, or out to its end, over a length in quarter notes.

    The shape says how a fade in rises: "linear", "fast start", "fast end", "steep fast start",
    "steep fast end", "slow start and end" or "steep slow start and end". A fade out falls the same
    way backwards in time, so two overlapping items with the same Fade cross evenly. "linear" keeps
    the level of a crossfade between takes of the same sound, and "fast start" keeps the power of
    one between unrelated sounds within about half a dB. A shape set in REAPER's window that is none
    of these reads as None. Fades are heard on audio items; on a MIDI item, REAPER does not apply them
    to what the instrument plays.
    """

    length: float = 0.0  # no fade when 0
    shape: str = "linear"

    def __post_init__(self) -> None:
        check_number("length", self.length, 0.0)
        if self.shape not in FADE_SHAPES:
            raise ValueError(f"shape is one of {list(FADE_SHAPES)}, not {self.shape!r}")


@dataclass(frozen=True)
class ItemState:
    name: str
    start: float
    length: float
    muted: bool
    fade_in: Fade = Fade()
    fade_out: Fade = Fade()


MAX_PITCH = 48.0  # semitones an audio item is shifted by, up or down


@dataclass(frozen=True)
class Audio:
    """What an item plays of its file, aside from its fades, envelopes and effects.

    An item longer than its file, or than the section of the file it loops, starts that over.
    """

    path: str  # on the machine REAPER runs on
    start_seconds: float = 0.0  # where in the file the item begins
    rate: float = 1.0  # 2 plays the file twice as fast
    reversed: bool = False  # whether it plays backwards from there
    volume_db: float = 0.0  # what the item and its take add to the file; SILENCE (-inf) when nothing is heard
    keeps_pitch: bool = True  # whatever the rate; else it sounds higher when faster, like a tape
    pitch: float = 0.0  # semitones it is shifted by, on top of what the rate does

    def __post_init__(self) -> None:
        check_text("path", self.path)
        check_number("start_seconds", self.start_seconds, 0.0)
        check_number("rate", self.rate, 0.01, 100.0)
        check_number("pitch", self.pitch, -MAX_PITCH, MAX_PITCH)
        check_volume(self.volume_db)
        if self.reversed and not self.start_seconds:
            raise ValueError("start_seconds is where playing backwards begins, so it must be after the start of the file")


@dataclass(frozen=True)
class EffectParameter:
    name: str
    value: float  # from 0 to 1, whatever the parameter's unit
    display: str  # as the effect shows it, such as "-6.0"


@dataclass(frozen=True)
class EffectState:
    """All settings of an effect, also those that are no parameters, as bytes only the effect understands."""

    effect: str  # the effect's own name, such as "VST3i: Surge XT (Surge Synth Team)"
    data: bytes

    @property
    def is_script(self) -> bool:
        """Whether it is of a JS effect."""
        return self.effect.startswith("JS:")

    def __post_init__(self) -> None:
        check_text("effect", self.effect)
        if not isinstance(self.data, bytes) or not self.data:
            raise ValueError("data must be bytes, and not empty")

    def __repr__(self) -> str:
        return f"<EffectState of {self.effect!r}, {len(self.data)} bytes>"
