# reabridge for Python

An asyncio client of the reabridge plug-in. Every function of REAPER's API that the plug-in serves
is a method of the connection, under its C name, taking the parameters the C function reads in the
same order.

```python
import asyncio
import reabridge

async def main():
    async with reabridge.connect() as reaper:  # 127.0.0.1:47800
        await reaper.InsertTrackAtIndex(0, True)
        track = await reaper.GetTrack(None, 0)
        await reaper.GetSetMediaTrackInfo_String(track, "P_NAME", "drums", True)
        print(await reaper.GetTrackName(track))  # (True, 'drums')

asyncio.run(main())
```

- A call answers with the return value, followed by the values of the output parameters as a
  tuple when there are any (`GetTrackUIVolPan(track)` answers `(ok, volume, pan)`).
- Projects, tracks, items, takes and envelopes are `reabridge.Handle`s. `None` stands for a null
  pointer: the current project, or an optional parameter left out.
- Keyword arguments use the schema's parameter names (`GetTrack(trackidx=0)`); see
  `src/reabridge/reaper.capnp`.
- Calls are sent as soon as they are made. Each costs one wake-up of REAPER's main thread (about
  10 ms on Linux) when awaited one by one, so send independent calls together, with
  `asyncio.gather` or by awaiting later. A call that returns a handle can be passed to another call
  before its answer arrives, and both go in one round trip.
