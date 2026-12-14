"""The states of JS effects, which REAPER gives only as a part of the text that describes a track.

An effect in that text is a run of lines from BYPASS to the next one, such as:

    BYPASS 0 0 0
    <JS loser/3BandEQ ""
    0 200 0 2000 0 0 - - ...
    >
    <JS_SER
    AAAAAAAAAAA=
    >
    FXID {9A4E7929-0E81-A5A6-D913-E2F825422B60}

Its state is what is inside <JS, the values of its sliders, and <JS_SER, what it saves itself, if it does.
"""

from __future__ import annotations

from .values import Error

SAVED = "<JS_SER"


def effect_lines(track: str, guid: str) -> list[str]:
    """The lines of one effect in the text of its track."""
    lines = track.split("\n")
    start = next((i for i, line in enumerate(lines) if line in ("<FXCHAIN", "<MASTERFXLIST")), len(lines))
    effects: list[list[str]] = []
    depth = 1
    for line in lines[start + 1 :]:
        if depth == 1 and line.startswith("BYPASS "):
            effects.append([])
        depth += line.startswith("<") - (line == ">")
        if not depth:
            break
        if effects:
            effects[-1].append(line)
    for effect in effects:
        if f"FXID {guid}" in effect:
            return effect
    raise Error("REAPER does not tell the state of the effect")


def _block(lines: list[str], opening: str) -> tuple[int, int] | None:
    """Where the lines inside a block begin and end."""
    start = next((i for i, line in enumerate(lines) if line.split(" ")[0] == opening), None)
    return None if start is None else (start + 1, lines.index(">", start))


def read_script(lines: list[str]) -> str:
    start, end = _block(lines, "<JS") or (0, 0)
    saved = _block(lines, SAVED)
    return "\n".join([*lines[start:end], *([SAVED, *lines[slice(*saved)], ">"] if saved else [])])


def with_script(lines: list[str], state: str) -> list[str]:
    """The lines of the effect with another state, and without its window, which would open elsewhere."""
    given = state.split("\n")
    saved = _block(given, SAVED)
    values = given[: saved[0] - 1] if saved else given
    inside = [*values, *(given[slice(*saved)] if saved else [])]
    if (saved and saved[1] != len(given) - 1) or any(line.startswith(("<", ">")) for line in inside):
        raise ValueError("the state is not one of a JS effect")
    old = _block(lines, SAVED)
    if old:
        lines = lines[: old[0] - 1] + lines[old[1] + 1 :]
    start, end = _block(lines, "<JS") or (0, 0)
    lines = [*lines[:start], *values, ">", *(given[saved[0] - 1 :] if saved else []), *lines[end + 1 :]]
    return [line.replace("FLOAT ", "FLOATPOS ", 1) if line.startswith("FLOAT ") else line for line in lines]
