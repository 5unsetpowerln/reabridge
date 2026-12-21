"""How the volume, pan and mute of a track, or a parameter of an effect, move in time."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .values import SHAPES, SILENCE, check_number, check_shape, check_volume, to_db, to_gain

if TYPE_CHECKING:
    from . import raw
    from .project import Effect, MasterTrack, Project, Track

# What REAPER calls the envelopes of a track, after its effects
ENVELOPES = {"volume": "<VOLENV2", "pan": "<PANENV2", "muted": "<MUTEENV"}
_FADER = 1  # the scaling mode of an envelope that holds volumes as the places of a fader
_FOREVER = 1e9  # seconds


@dataclass(frozen=True)
class Point:
    """A value at a moment, counted in quarter notes from the start of the project.

    shape is how the value goes on to the next point: "linear", "hold" until there, "slow start and
    end", "fast start", "fast end", or "bezier" with a tension from -1 to 1.
    """

    position: float
    value: float
    shape: str = "linear"
    tension: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "position", check_number("position", self.position, 0.0))
        if self.value != SILENCE:
            check_number("value", self.value, -150.0, 12.0)  # what is being moved may allow less
        check_shape(self.shape, self.tension)


def check_points(points: list[Point], name: str) -> None:
    """That the points hold what the named thing takes; parameters of effects take 0 to 1."""
    low = -1.0 if name == "pan" else 0.0
    for point in points:
        if not isinstance(point, Point):
            raise TypeError(f"change must return Points, not {point!r}")
        check_volume(point.value) if name == "volume" else check_number("value", point.value, low, 1.0)


@dataclass(frozen=True)
class Envelope:
    """What moves something, as it is in REAPER."""

    get: Callable[[raw.Reaper, bool], raw.Call]  # in a batch, and whether to create it
    chunk: str | None  # what REAPER gives for it as a whole, or None when there is none yet
    points: list[Point]
    active: bool
    to_raw: Callable[[float], float]
    scaling: int  # of the results of to_raw


async def read_envelope(of: Track | MasterTrack | Effect, name: str) -> Envelope:
    from .project import Effect, _Changed, _retry

    track = of.track if isinstance(of, Effect) else of
    project, handle = track._project, track._existing()
    if isinstance(of, Effect):
        names = [parameter.name for parameter in await of.parameters()]
        number = of._find_parameter(names, name)
    elif name in ENVELOPES:
        number = None
    else:
        raise ValueError(f"the automation of a track is one of {list(ENVELOPES)}, not {name!r}")

    async def attempt() -> Envelope:
        if number is None:
            key = ENVELOPES[name]
            get = lambda r, create: r.GetTrackEnvelopeByChunkName(handle, key)  # noqa: E731
            to_raw, from_raw = {
                "volume": (to_gain, to_db),
                "pan": (lambda pan: -pan or 0.0,) * 2,  # to the left is positive in envelopes
                "muted": (lambda muted: 1.0 - muted,) * 2,
            }[name]
        else:
            index = (await project._effect_guids(handle)).index(of._guid)
            get = lambda r, create: r.GetFXEnvelope(handle, index, number, create)  # noqa: E731
            ((_, low, high, middle),) = await of._read(lambda r, index: [r.TrackFX_GetParamEx(handle, index, number)])
            to_raw, from_raw = _parameter_scale(low, middle, high)
        envelope = await get(project._raw, False)
        if envelope is None:
            if number is None:
                raise ValueError(f"{of!r} has no automation named {name!r}")
            return Envelope(get, None, [], False, to_raw, 0)
        count = await project._raw.CountEnvelopePointsEx(envelope, -1)

        def record(r: raw.Reaper, _: raw.Call) -> list[raw.Call]:
            return [
                r.GetEnvelopeStateChunk(envelope, False),
                r.GetEnvelopeScalingMode(envelope),
                r.GetSetEnvelopeInfo_String(envelope, "ACTIVE", "", False),
                r.CountEnvelopePointsEx(envelope, -1),
                *(r.GetEnvelopePointEx(envelope, -1, i) for i in range(count)),
            ]

        (_, chunk), scaling, (_, active), same_count, *found = await project._read(record)
        if same_count != count:
            raise _Changed
        places = await project._read(lambda r, project: [r.TimeMap2_timeToQN(project, each[1]) for each in found])
        values = await scaled(project, scaling, [each[2] for each in found], back=True)
        shapes = {number: shape for shape, (number, _) in SHAPES.items()}
        points = [
            _existing_point(place, from_raw(value), shapes.get(shape, "linear"), tension)
            for place, value, (_, _, _, shape, tension, _) in zip(places, values, found)
        ]
        if active != "1" and len(points) == 1:  # REAPER keeps one where all were deleted
            points = []
        return Envelope(get, chunk, points, active == "1", to_raw, scaling)

    return await _retry(attempt)


def _parameter_scale(
    low: float, middle: float, high: float
) -> tuple[Callable[[float], float], Callable[[float], float]]:
    """Between a parameter's value from 0 to 1, and the value its automation holds.

    REAPER puts the middle of the range at 0.5, and goes in a straight line from there to either
    end, as TrackFX_GetParamNormalized does. The middle is not halfway for some, such as gains.
    """
    if not low < middle < high:
        middle = (low + high) / 2
    if not low < high:
        return (lambda value: low), (lambda value: 0.0)

    def to_raw(value: float) -> float:
        if value <= 0.5:
            return low + 2 * value * (middle - low)
        return middle + (2 * value - 1) * (high - middle)

    def from_raw(value: float) -> float:
        if value <= middle:
            return (value - low) / (middle - low) / 2
        return 0.5 + (value - middle) / (high - middle) / 2

    return to_raw, from_raw


async def scaled(project: Project, scaling: int, values: list[float], back: bool = False) -> list[float]:
    """The values as an envelope holds them, or back from there."""
    if scaling != _FADER:
        return values
    return await project._read(
        lambda r, _: [(r.ScaleFromEnvelopeMode if back else r.ScaleToEnvelopeMode)(scaling, value) for value in values]
    )


def write_envelope(batch: raw.Batch, envelope: Envelope, points: list[tuple[float, float, Point]]) -> None:
    """Replaces all points by others, given with their times and raw values."""
    r = batch.require
    handle = envelope.get(r, bool(points))
    batch.attempt.DeleteEnvelopePointRangeEx(handle, -1, -_FOREVER, _FOREVER)  # fails when there are none
    for time, value, point in points:
        r.InsertEnvelopePointEx(handle, -1, time, value, SHAPES[point.shape][0], point.tension, False, True)
    if points:  # REAPER put a point at the start when the last one was deleted
        batch.attempt.DeleteEnvelopePointRangeEx(handle, -1, -_FOREVER, min(time for time, *_ in points) - 1e-6)
    r.Envelope_SortPointsEx(handle, -1)
    if envelope.active != bool(points):
        for key in ("ACTIVE", "VISIBLE"):
            r.GetSetEnvelopeInfo_String(handle, key, str(int(bool(points))), True)


def _existing_point(position: float, value: float, shape: str, tension: float) -> Point:
    """A point as it is in REAPER, which may lie where a new one may not."""
    from .project import _existing

    values: dict[str, Any] = {"position": position, "value": value, "shape": shape}
    return _existing(Point, **values, tension=tension if shape == "bezier" else 0.0)
