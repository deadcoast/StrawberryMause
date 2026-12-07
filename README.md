# StrawberryMaus

Record, edit, save, and replay mouse timelines on Windows and macOS. BerryTimeline
edits event timing; BerryWindow shows and edits positions on the selected display.
Sessions stay local in portable `.maus` files.

**StrawberryMauseWin** is the active development, polish, and testing target.
**StrawberryMauseMac** is maintained legacy. Its tests and further platform
development resume after Windows is operational, polished, tested, and the MIVIM
user/agent team explicitly records `windows_live_approval` (`PAC-014`). That
approval opens the macOS revisit and release planning phase (`OGM-032`).

## Run from this checkout

Use the declared uv environment with Python 3.11–3.14. Windows source builds also
require existing x64 MSVC **14.44.35207** and Windows SDK **10.0.26100.0**; the exact
build inputs live in [windows.json](build_support/windows.json). Check the
toolchain before synchronizing the editable package:

```sh
uv run --no-project --python 3.13 python scripts/build_native.py --preflight
```

The helper reports missing requirements and compiles with the installed tools.
During the native interface migration (`PAC-016`–`PAC-020`), editable builds
require the complete native source inventory. An existing environment can
continue running the current Qt frontend with `uv run --no-sync maus gui`.

Install the declared environment:

```sh
uv sync --locked
uv run --no-sync maus gui
```

After changing native source, rebuild the DLL and its source manifest:

```sh
uv run --no-sync python scripts/build_native.py
```

The native Windows development frontend uses QtCore and the compiled Win32 host:

```sh
uv run --no-sync python -m maus.ui.windows.app recording.maus
```

Its hidden initialization check creates no visible windows and sends no input:

```sh
uv run --no-sync python -m maus.ui.windows.app --hidden-smoke-test
```

Native workflow, accessibility, and rendering verification is tracked in
`PAC-016`–`PAC-020`. The default `maus gui` entry retains the Qt compatibility
frontend until that parity review is complete. Native input and performance
acceptance remain separate in `PAC-011`; automated results do not grant release
approval.

To open a file directly:

```sh
uv run --no-sync strawberrymaus-desktop recording.maus
```

Choose a display, select **Record**, make a short gesture, and select **Stop**.
Review the timeline, save the session, and reopen it before playback. **Play sends
real mouse input**; Space pauses/resumes and Escape stops playback. Recording and
playback report native failures; neither substitutes synthetic input.

macOS requires Input Monitoring for capture and Accessibility for playback.
Windows input into applications running at a higher privilege level can be denied.
See [installation and permissions](Docs/user/Installation-Permissions.md).
macOS testing is deferred until Windows live approval. Historical boundary tests
remain preserved; they do not establish native macOS acceptance or block the
Windows milestone. PACER records the approval and platform evidence separately.

## Guides

- [Getting started](Docs/user/Getting-Started.md)
- [Recording](Docs/user/Recording-Guide.md), [editing](Docs/user/Editing-Guide.md),
  and [playback](Docs/user/Playback-Guide.md)
- [Troubleshooting and recording recovery](Docs/user/Troubleshooting.md)
- [Application index](Docs/App-Index.md) and [documentation map](Docs/INDEX.maus.md)
- [Original architecture](Docs/sys-architecture.md),
  [implementation design](Docs/project_design/json/implementation_guide.md), and
  [Mauson source language](LANG-OVERVIEW.md)

## Command line

```sh
uv run --no-sync maus record --duration 5 --out recording.maus
uv run --no-sync maus validate recording.maus
uv run --no-sync maus summary recording.maus
uv run --no-sync maus play recording.maus --dry-run
uv run --no-sync maus export recording.maus --format mp4 --out movement.mp4
```

Remove `--dry-run` to inject native playback. Use `--display` to choose a native
display identifier. `maus record --demo` generates explicitly labeled synthetic
examples; it is an opt-in test tool, never a permission fallback.
See [examples](examples/README.md).

MP4 exports render the recorded movement on a reference canvas with its overlay;
they contain no desktop footage. The declared FFmpeg wheel supplies the encoder.
The desktop also offers native `.maus`, JSON with explicit coordinate units, and
AppleScript exports, plus local declarative plugins and reversible pattern edits.

## Standalone desktop builds

Build and verify StrawberryMauseWin on Windows:

```sh
uv sync --locked --group bundle
uv run --no-sync python scripts/build_desktop.py
uv run --no-sync python scripts/build_desktop.py --console
uv run --no-sync python scripts/check_desktop.py
uv run --no-sync python scripts/archive_desktop.py --verify
```

Windows output is `dist/desktop/StrawberryMaus/StrawberryMaus.exe`; keep its whole
folder together. The separate `dist/desktop/maus/` folder contains the command-line
helper. Builds are unsigned. The Windows archive is
`dist/StrawberryMaus-windows.zip`; rebuild and verify it after source changes.
The native Windows development bundle is built and checked separately:

```sh
uv run --no-sync python scripts/build_desktop.py --native-windows
uv run --no-sync python scripts/build_desktop.py --native-windows --console
uv run --no-sync python scripts/check_desktop.py --native-windows
uv run --no-sync python scripts/archive_desktop.py --native-windows --verify
```

Its GUI and CLI folders are under `dist/native-desktop/`, with the archive at
`dist/StrawberryMaus-native-windows.zip`. These checks cover hidden startup,
shutdown, the packaged native DLL, and bundled video export. Visible interaction
and native input acceptance remain in PACER; the default launcher remains Qt.

The retained macOS builder produces
`dist/desktop/StrawberryMaus.app` and `dist/StrawberryMaus-macos.tar.gz`;
its build and verification phase is deferred until `windows_live_approval`.

Native performance acceptance remains open in `OGM-023`. The former Qt frontend's
Windows harness covers capture, journal, timeline, and visible overlay painting.
Its recorded five-second trial delivered all 750 events, with a maximum capture interval
of 7.70 ms and input-to-paint latency of 4.34 ms. CPU remains above the strict 5%
target at 20.94% of one core. An accelerated 432,000-event workload simulating one
hour peaked at 129.3 MB with the visible Windows overlay, above the 100 MB target.
These measurements do not establish the new Win32 frontend's performance, an
actual one-hour native soak, or macOS operation. PACER links the source-bound
reports and remaining acceptance work. Native input checks are currently deferred;
hidden-window and offscreen checks continue without cursor or keyboard injection.

## Development through PACER

Read [AGENTS.md](AGENTS.md), [.PACER/README.md](.PACER/README.md), and
[.PACER/AGENTS.md](.PACER/AGENTS.md). The four root CSV registers connect source,
requirements, tasks, and acceptance evidence. Query relevant rows rather than
reading the registers whole:

```sh
uv run --no-sync python scripts/pacer.py ready
uv run --no-sync python scripts/pacer.py health
uv run --no-sync python scripts/pacer.py active
uv run --no-sync python scripts/pacer.py query --path src/maus/domain/session.py
uv run --no-sync python scripts/pacer.py validate
uv run --no-sync python scripts/check_docs.py
uv run --no-sync ruff check src scripts tests
uv run --no-sync pyright src scripts tests
uv run --no-sync pytest
uv build
uv run --no-sync python scripts/check_wheel.py
```

The TypeScript interchange reader uses `npm ci`, `npm run build`, and `npm test`.
Its `.maus` schema matches the Python session contract.

Useful AST, Bayesian tag, and configuration-analysis utilities remain installed.
The Bayesian model is packaged; using it does not train from the current directory
or write into the installation. Unfinished documentation and scientific concepts
are preserved in [research/](research/README.md). Cloud collaboration remains
retained roadmap scope, with its requirements in PACER.
