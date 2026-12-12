# reabridge

A REAPER extension plug-in that exposes REAPER's API to other processes over
[Cap'n Proto RPC](https://capnproto.org/rpc.html). The interface is `schema/reaper.capnp`.

The plug-in listens on `127.0.0.1:47800`, or on the address in the environment variable
`REABRIDGE_LISTEN` when REAPER starts.

## Development

Requirements: CMake, Ninja, a C++20 compiler, REAPER, Xvfb, xdotool and mise.

| Task | Command |
|---|---|
| Build the plug-in | `mise run build` |
| Start REAPER headless with the plug-in | `mise run reaper:start` |
| Quit the headless REAPER | `mise run reaper:stop` |

The headless REAPER runs on the virtual display `:99` (override with `REABRIDGE_DISPLAY`).
Its resource directory, home directory and logs live under `.dev/`, so nothing is written
to the user's REAPER configuration. The plug-in's messages go to `.dev/reaper.log`.
