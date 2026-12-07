# StrawberryMaus Application Index

Start with [Getting Started](user/Getting-Started.md). The desktop application
supports native Windows and macOS backends, a local timeline editor, and portable
`.maus` sessions. Actual platform acceptance is recorded in the root PACER registers.

## Daily use

- [Install and grant permissions](user/Installation-Permissions.md)
- [Record native input](user/Recording-Guide.md)
- [Edit events and overlay positions](user/Editing-Guide.md)
- [Batch editing and merging](user/Advanced-Editing.md)
- [Play, pause, and stop](user/Playback-Guide.md)
- [Recover recordings and diagnose errors](user/Troubleshooting.md)
- [Keyboard shortcuts](project_design/keybinds/Keybinds.md)

## Commands

```sh
uv run --no-sync maus gui
uv run --no-sync maus record --duration 5 --out recording.maus
uv run --no-sync maus validate recording.maus
uv run --no-sync maus summary recording.maus
uv run --no-sync maus play recording.maus --dry-run
```

The compatibility scripts `capture_pipeline.py`, `maus_validate.py`, and
`maus_playback.py` forward to the installed command. Capture `auto` and `real`
require native access; only explicitly requested `stub`/`--demo` generates
synthetic events. Playback without `--dry-run` sends real input.

## Source and design

- [PACER entrypoint](../AGENTS.md)
- [Documentation map](INDEX.maus.md)
- [Original architecture](sys-architecture.md)
- [Portable file contract](project_design/reference/File-Format.md)
- [Retained research](../research/README.md)
