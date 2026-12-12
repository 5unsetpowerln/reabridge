"""How names of REAPER's C API map to names in the Cap'n Proto schema.

tools/generate.py loads this file too, so the schema and the library cannot disagree.
"""

import re

_SUFFIXES = ("InOutOptional", "InOut", "OutOptional", "InOptional", "OutWantNeedBig", "OutNeedBig", "NeedBig", "Optional", "Out")


def lower_camel(name: str) -> str:
    """Turns a C identifier into a Cap'n Proto one, such as TrackFX_GetCount into trackFXGetCount."""
    parts = [part for part in name.split("_") if part]
    head = parts[0]
    upper = len(head) - len(head.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))
    if upper == len(head):
        head = head.lower()
    elif upper > 1:
        # "GUIDToString" -> "guidToString": the last capital starts the next word.
        head = head[: upper - 1].lower() + head[upper - 1 :]
    else:
        head = head[:1].lower() + head[1:]
    return head + "".join(part[:1].upper() + part[1:] for part in parts[1:])


def field_name(parameter: str) -> str:
    """The schema name of a parameter, without the suffix that tells its direction (posOut -> pos)."""
    for suffix in _SUFFIXES:
        if parameter.endswith(suffix) and len(parameter) > len(suffix):
            return lower_camel(parameter[: -len(suffix)])
    return lower_camel(parameter)


# Functions whose names differ only by underscores, which the schema cannot keep.
_METHOD_OVERRIDES = {"GetMediaItem_Track": "getMediaItemUnderscoreTrack"}


def method_name(function: str) -> str:
    return _METHOD_OVERRIDES.get(function) or lower_camel(function)


_WORD = re.compile(r"^[a-z][A-Za-z0-9]*$")


def is_schema_name(name: str) -> bool:
    return bool(_WORD.match(name))
