"""An asyncio client of the reabridge plug-in.

Every function of REAPER's API that the plug-in serves is a method of Reaper under its C name, and
takes the parameters the C function reads, in the same order:

    async with raw.connect() as reaper:
        track = await reaper.GetTrack(None, 0)
        ok, name = await reaper.GetTrackName(track)

A call answers with the C function's return value, followed by the values of its output
parameters as a tuple when it has any. Calls are sent as soon as they are made, and run on
REAPER's main thread in the order they arrive; a call that returns a handle can be passed to
further calls before its answer arrives. On Linux that thread wakes about every 10 ms, so make calls
that do not depend on each other without waiting in between.

Projects, tracks, items, takes and envelopes are Handles, and None stands for a null pointer: the
current project, or an optional parameter left out. Connection.batch() runs calls with nothing in
between.
"""

from __future__ import annotations

import contextlib
import functools
import os
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import capnp

from .. import naming

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 47800


@functools.cache
def load_schema():
    """The Cap'n Proto schema of the plug-in's entry point, shipped with this package."""
    pycapnp_dir = os.path.dirname(os.path.dirname(capnp.__file__))
    return capnp.load(str(Path(__file__).with_name("bridge.capnp")), imports=[pycapnp_dir])


class Handle:
    """A REAPER object, such as a project, track or item, held by the plug-in.

    It stays valid as long as the object exists in REAPER; a call given a handle to an object that
    was deleted fails. Two handles to the same object are different handles.
    """

    __slots__ = ("kind", "capability")

    def __init__(self, kind: str, capability: Any):
        self.kind = kind
        self.capability = capability

    def __repr__(self) -> str:
        return f"<reabridge.raw.Handle {self.kind}>"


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
            elif which == "list":
                values.append(list(getattr(response, name)))
            else:
                values.append(getattr(response, name))
        if not values:
            return None
        return values[0] if len(values) == 1 else tuple(values)

    def __repr__(self) -> str:
        return f"<reabridge.raw function {self.c_name}({', '.join(p[0] for p in self._params)})>"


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
    raise TypeError(f"expected a reabridge.raw.Handle or a pending Call, not {type(value).__name__}")


class Reaper:
    """REAPER's API, whose functions are the attributes of this object."""

    def __init__(self, client: Any):
        self._client = client
        self._methods = _reaper_schema().Reaper.schema.methods
        self._interfaces = {
            getattr(_reaper_schema(), name).schema.node.id: name
            for name in ("ReaProject", "MediaTrack", "MediaItem", "MediaItemTake", "TrackEnvelope", "PcmSource", "AudioAccessor", "ProjectMarker", "MidiEditor", "ActionSection")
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


class Batch:
    """Calls that run together, with nothing the user or another client does in between.

    Calls on check run first, and change nothing: when one fails, nothing else runs. Then calls on
    attempt and require run in order until one fails. require also fails when a function returns
    False, None or a negative integer. Calls on cleanup run after those in any case, and calls on
    recovery last and only if a call on attempt, require or cleanup failed. Their answers arrive once run() has been called, so do
    not await them before.
    """

    def __init__(self, client: Any, recorders: Any):
        self._client = client
        self.check = Reaper(recorders.check)
        self.attempt = Reaper(recorders.attempt)
        self.require = Reaper(recorders.require)
        self.cleanup = Reaper(recorders.cleanup)
        self.recovery = Reaper(recorders.recovery)

    async def expect(self, text: str | None) -> Reaper:
        """Like check, but a call on it fails the batch unless the first text it answers is this.

        None expects no text. Checks that what was read before making the batch still holds.
        """
        return Reaper((await self._client.expect(**({} if text is None else {"text": text}))).reaper)

    async def run(self) -> None:
        """Runs the recorded calls, and raises what made them fail."""
        await self._client.run()

    async def defer(self) -> None:
        """Leaves it to the plug-in to run the calls once what expect() is for holds.

        Returns after a first try, which may have run them, and the connection may be closed before
        they run. When a call on check
        fails, the batch is discarded. The calls answer with an error, whatever becomes of them.
        """
        await self._client.defer()

    async def guard(self) -> Guard:
        """Leaves it to the plug-in to run the calls when the guard is released, or the connection ends.

        Then, when a call on check fails, or one on expect() does not answer what it is to, nothing
        runs. The calls answer with an error, whatever becomes of them.
        """
        return Guard((await self._client.guard()).guard)


class Guard:
    """Holds back a batch that runs when this is released, or when its connection ends."""

    def __init__(self, client: Any):
        self._client: Any = client

    def release(self) -> None:
        """Runs the batch, unless it has been released already."""
        self._client = None


class Connection(Reaper):
    """A connection to the plug-in, which calls REAPER's functions one by one or in a Batch."""

    def __init__(self, bridge: Any, host: str):
        super().__init__(bridge.reaper().reaper)
        self._bridge = bridge
        self.host = host

    async def batch(self) -> Batch:
        batch = (await self._bridge.batch()).batch
        return Batch(batch, await batch.calls())


@functools.cache
def _reaper_schema():
    pycapnp_dir = os.path.dirname(os.path.dirname(capnp.__file__))
    return capnp.load(str(Path(__file__).with_name("reaper.capnp")), imports=[pycapnp_dir])


class _Loop(threading.local):
    """pycapnp's event loop of a thread, which can run only once and so is shared."""

    users = 0
    context: Any = None


_loop = _Loop()


@contextlib.asynccontextmanager
async def _event_loop() -> AsyncIterator[None]:
    if _loop.users == 0:
        _loop.context = capnp.kj_loop()
        await _loop.context.__aenter__()
    _loop.users += 1
    try:
        yield
    finally:
        _loop.users -= 1
        if _loop.users == 0:
            await _loop.context.__aexit__(None, None, None)


MAX_MESSAGE_WORDS = 1 << 27  # words of 8 bytes in a message read, 1 GiB, as the plug-in reads


@contextlib.asynccontextmanager
async def connect(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> AsyncIterator[Connection]:
    """Connects to the plug-in, running pycapnp's event loop for as long as the connection is open."""
    async with _event_loop():
        stream = await capnp.AsyncIoStream.create_connection(host, port)
        client = capnp.TwoPartyClient(stream, traversal_limit_in_words=MAX_MESSAGE_WORDS)
        try:
            yield Connection(client.bootstrap().cast_as(load_schema().Bridge), host)
        finally:
            stream.close()
