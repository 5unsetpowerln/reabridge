"""An asyncio client of the reabridge plug-in.

Every function of REAPER's API that the plug-in serves is a method of Reaper under its C name, and
takes the parameters the C function reads, in the same order:

    async with reabridge.connect() as reaper:
        track = await reaper.GetTrack(None, 0)
        ok, name = await reaper.GetTrackName(track)

A call answers with the C function's return value, followed by the values of its output
parameters as a tuple when it has any. Calls are sent as soon as they are made, and run on
REAPER's main thread in the order they arrive; a call that returns a handle can be passed to
further calls before its answer arrives.
"""

from __future__ import annotations

import contextlib
import functools
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import capnp

from . import naming

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 47800


@functools.cache
def load_schema():
    """The Cap'n Proto schema of the plug-in's interface, shipped with this package."""
    pycapnp_dir = os.path.dirname(os.path.dirname(capnp.__file__))
    return capnp.load(str(Path(__file__).with_name("reaper.capnp")), imports=[pycapnp_dir])


class Handle:
    """A REAPER object (a project, track, item, take or envelope) held by the plug-in.

    It stays valid as long as the object exists in REAPER; a call given a handle to an object that
    was deleted fails. Two handles to the same object are different handles.
    """

    __slots__ = ("kind", "capability")

    def __init__(self, kind: str, capability: Any):
        self.kind = kind
        self.capability = capability

    def __repr__(self) -> str:
        return f"<reabridge.Handle {self.kind}>"


class Call:
    """A call sent to REAPER. Await it for its answer, or pass it as a handle to another call."""

    __slots__ = ("_method", "_promise")

    def __init__(self, method: _Method, promise: Any):
        self._method = method
        self._promise = promise

    def __await__(self):
        return self._answer().__await__()

    async def _answer(self):
        return self._method.decode(await self._promise)

    def _pipelined_handle(self) -> Any:
        if not self._method.returns_handle:
            raise TypeError(f"{self._method.c_name} does not return a handle")
        return self._promise.result


class _Method:
    def __init__(self, client: Any, c_name: str, name: str, method: Any, interfaces: dict[int, str]):
        self._client = client
        self.c_name = c_name
        self._name = name
        self._params = [_field(f, interfaces) for f in method.param_type.fields_list]
        self._results = [_field(f, interfaces) for f in method.result_type.fields_list]
        self.returns_handle = bool(self._results) and self._results[0][0] == "result" and self._results[0][2] is not None

    def __call__(self, *args: Any, **kwargs: Any) -> Call:
        if len(args) > len(self._params):
            raise TypeError(f"{self.c_name} takes {len(self._params)} arguments but {len(args)} were given")
        values = dict(zip((p[0] for p in self._params), args))
        for key, value in kwargs.items():
            if key not in {p[0] for p in self._params}:
                raise TypeError(f"{self.c_name} has no parameter {key!r}; it has {[p[0] for p in self._params]}")
            if key in values:
                raise TypeError(f"{self.c_name} got {key!r} twice")
            values[key] = value
        request = self._client._request(self._name)
        for name, which, _, optional in self._params:
            value = values.get(name)
            if value is None:
                continue  # A missing handle, string or optional value is passed to REAPER as null.
            if which == "interface":
                setattr(request, name, _capability(value))
            elif optional:
                setattr(request, name, {"value": value})
            else:
                setattr(request, name, value)
        return Call(self, request.send())

    def decode(self, response: Any) -> Any:
        values = []
        for name, which, kind, _ in self._results:
            if which in ("interface", "text") and not response._has(name):
                values.append(None)
            elif kind is not None:
                values.append(Handle(kind, getattr(response, name)))
            else:
                values.append(getattr(response, name))
        if not values:
            return None
        return values[0] if len(values) == 1 else tuple(values)

    def __repr__(self) -> str:
        return f"<reabridge function {self.c_name}({', '.join(p[0] for p in self._params)})>"


def _field(field: Any, interfaces: dict[int, str]) -> tuple[str, str, str | None, bool]:
    """(name, kind of type, handle kind or None, whether it is an optional value)."""
    slot_type = field.proto.slot.type
    which = slot_type.which()
    kind = interfaces[slot_type.interface.typeId] if which == "interface" else None
    return field.proto.name, which, kind, which == "struct"


def _capability(value: Any) -> Any:
    if isinstance(value, Handle):
        return value.capability
    if isinstance(value, Call):
        return value._pipelined_handle()
    raise TypeError(f"expected a reabridge.Handle or a pending Call, not {type(value).__name__}")


class Reaper:
    """A connection to the plug-in, whose attributes are the functions of REAPER's API."""

    def __init__(self, client: Any):
        schema = load_schema()
        self._client = client
        self._methods = schema.Reaper.schema.methods
        self._interfaces = {
            getattr(schema, name).schema.node.id: name
            for name in ("ReaProject", "MediaTrack", "MediaItem", "MediaItemTake", "TrackEnvelope")
        }

    def __getattr__(self, c_name: str) -> _Method:
        if c_name.startswith("_"):
            raise AttributeError(c_name)
        name = naming.method_name(c_name)
        if name not in self._methods:
            raise AttributeError(f"REAPER's API has no function {c_name!r} that reabridge serves")
        method = _Method(self._client, c_name, name, self._methods[name], self._interfaces)
        setattr(self, c_name, method)
        return method


@contextlib.asynccontextmanager
async def connect(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> AsyncIterator[Reaper]:
    """Connects to the plug-in, running pycapnp's event loop for as long as the connection is open."""
    async with capnp.kj_loop():
        stream = await capnp.AsyncIoStream.create_connection(host, port)
        client = capnp.TwoPartyClient(stream)
        try:
            yield Reaper(client.bootstrap().cast_as(load_schema().Reaper))
        finally:
            stream.close()
