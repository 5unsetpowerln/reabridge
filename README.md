# reabridge

A REAPER extension plug-in that exposes REAPER's API to other processes.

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
