# reabridge

A REAPER extension plug-in that exposes REAPER's API to other processes over
[Cap'n Proto RPC](https://capnproto.org/rpc.html). The entry point is `schema/bridge.capnp`, and
REAPER's functions are in `schema/reaper.capnp`.

## Installation

Build the plug-in (see Development), copy it into the `UserPlugins` folder of REAPER's resource
directory, and restart REAPER.

| REAPER for | File | Folder |
|---|---|---|
| Windows | `build/windows/reaper_reabridge.dll` | `%APPDATA%\REAPER\UserPlugins` |
| Linux | `build/reaper_reabridge.so` | `~/.config/REAPER/UserPlugins` |

A portable REAPER has its resource directory elsewhere; the action "Show REAPER resource path in
explorer" opens it.

## The interface

`tools/generate.py` generates `schema/reaper.capnp`, and the C++ server behind it, from the REAPER
SDK's `reaper_plugin_functions.h`. Each function of REAPER's API becomes a method of `Reaper`, named in
lower camel case (`GetTrackName` becomes `getTrackName`); the naming rules are in
`python/src/reabridge/naming.py`.

- Parameters keep their order. Pointer parameters whose names end in `Out` become results, those
  ending in `InOut` become both, and those ending in `InOptional` become optional structs. A string
  buffer and its `_sz` size become one `Text`, and a `const char*` with a `_sz` size, or a buffer with
  a pointer to its size, one `Data` (MIDI bytes). The return value is the result `result`.
- What a declaration does not tell, such as how long an array is, is in the tables at the top of
  `tools/generate.py`, taken from the function's description in the header.
- Projects, tracks, items, takes, envelopes, regions and markers are capabilities. One refers by GUID,
  since REAPER reuses the addresses of deleted objects: it never reaches another object, follows
  its own through undo and redo, and fails the call when the object no longer exists. Projects have
  no GUID, so one is only checked to be open. A missing project means the current one.
- The media sources of takes are capabilities too. They have no GUID either, so one is only checked to
  be in use in the project.
- Audio accessors, which read the samples of a track or take, belong to the client. One is destroyed
  when the client lets go of it or disconnects, and fails once its track or take is gone.
- Sources created with `PCM_Source_CreateFrom...` belong to the client in the same way, until
  `SetMediaItemTake_Source` gives one to a take. The source it replaces is destroyed.
- MIDI editors, the only windows served, and the sections of the action list are capabilities too. A
  call on an editor that was closed fails.
- A function is left out when the direction or the type of a parameter cannot be told from the
  header (other windows, LICE bitmaps, callbacks and so on). `mise run generate` lists them.
- The schema is committed, and an ordinal never changes once given. The build fails when the
  schema is not what the header generates.

Every call runs on REAPER's main thread, which on Linux wakes about every 10 ms. Calls sent without
waiting for each other's answers run in the same wake-up, and capabilities a call returns can be
passed to further calls before the answer arrives (promise pipelining).

REAPER does other work between calls, so the user or another client may act there, and a client
may vanish halfway. `Bridge.batch` makes a batch instead: it records calls made on ordinary
`Reaper` capabilities and runs them in one go, or not at all when the client goes away first. A
batch can first check that what the client read still holds, and does nothing otherwise. It stops at
its first failure, and has calls that clean up in any case and calls that recover from a failure.
Avoid functions that open a dialog in one: REAPER does other work while it is open.

A batch can also be deferred. The plug-in then keeps it, whether or not the client stays, and runs it
once what the client expects holds. The Python library uses this for REAPER's layout of items, which
REAPER works out only for the project in front: items added behind another tab would stay out of sight
when the user brings their project to the front.

## Clients

`python/` is the Python library. The package `reabridge` works on tracks, notes and effects in edits
that cannot leave a project half changed, and `reabridge.raw` calls REAPER's API by its C names
(`await reaper.GetTrackName(track)`). See `python/README.md`.

The plug-in listens on port 47800 of every network interface (`0.0.0.0:47800`), without
authentication, so whoever can reach the port can control REAPER. To listen elsewhere, set the
environment variable `REABRIDGE_LISTEN` (such as `127.0.0.1:47800`) before REAPER starts.

## Development

Requirements: CMake, Ninja, a C++20 compiler, REAPER, Xvfb, xdotool and mise.

| Task | Command |
|---|---|
| Build the plug-in | `mise run build` |
| Build the plug-in for Windows | `mise run build:windows` |
| Start REAPER headless with the plug-in | `mise run reaper:start` |
| Quit the headless REAPER | `mise run reaper:stop` |
| Regenerate the schema after updating the REAPER SDK | `mise run generate` |
| Set up `.dev/venv` with the Python library | `mise run python:setup` |
| Run the Python library's tests against a headless REAPER | `mise run test` |
| Format the C++ sources (LLVM style, 4-space indents) | `mise run format` |

The Windows build makes `build/windows/reaper_reabridge.dll`. It needs, under `.dev/`:

- `llvm/`: LLVM for Linux, from its [releases](https://github.com/llvm/llvm-project/releases)
- `xwin/sdk/`: the headers and libraries of MSVC and the Windows SDK, from
  `xwin splat --output .dev/xwin/sdk` ([xwin](https://github.com/Jake-Shadle/xwin)), which asks you to
  accept Microsoft's license

To test against a REAPER for Windows from WSL, give pytest the address the plug-in listens on and a
directory on a Windows drive. The tests delete the tracks of the open project, so use a REAPER started
for them, with its own settings (`reaper.exe -newinst -cfgfile <full path of a reaper.ini>`):

```sh
REABRIDGE_HOST=<address> .dev/venv/bin/pytest python --basetemp=/mnt/c/<empty directory>
```

When another REAPER runs on that Windows, give the one for the tests a port of its own with
`REABRIDGE_LISTEN`, and pytest the same one in `REABRIDGE_PORT`.

The headless REAPER runs on the virtual display `:99` (override with `REABRIDGE_DISPLAY`).
Its resource directory, home directory and logs live under `.dev/`, so nothing is written
to the user's REAPER configuration. The plug-in's messages go to `.dev/reaper.log`.
