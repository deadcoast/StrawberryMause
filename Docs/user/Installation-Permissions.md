# Installation and Permissions

## Environment

The source checkout uses uv and the locked dependencies in `pyproject.toml` and
`uv.lock`. Python 3.11–3.14 is supported by the package declaration.

```sh
uv sync --locked
uv run --no-sync maus gui
```

Windows and macOS have native backends. Linux can run portable data and offscreen
UI tests, but has no native capture/playback backend. A successful offscreen test
does not establish native desktop acceptance.

## macOS

Open **System Settings → Privacy & Security** and grant:

- **Input Monitoring** for passive mouse capture.
- **Accessibility** for native playback.

Grant access to the application or launcher identity actually running the process;
terminal-launched Python and a desktop bundle may have different entries. Restart
that launcher after changing permissions if macOS requires it. The app reports
missing permissions; it does not manufacture a recording or silently prompt for
unrelated access.

The current overlay draws its own grid and event markers using display geometry.
It does not record the screen and does not require Screen Recording for alignment.
Earlier design documents describe broader visual-context ambitions; those are not
implemented screen-capture behavior. Native macOS permission, Retina, and
multi-display acceptance still require execution on macOS.

## Windows

Run StrawberryMaus in the interactive desktop session. Its input backend uses
native mouse hooks and injection. Windows can block injection into an application
running with higher privileges; a zero-result native injection is an error, not
successful playback. Secure desktops are outside the normal application session.

## Verify your setup

Choose the display, record a short gesture, stop, and inspect the resulting nodes.
Save and reopen the session. Test playback in a target application you control,
with Escape available. An overlay appearing alone does not prove native capture.

See [Troubleshooting](Troubleshooting.md#permissions).
