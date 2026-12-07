# Export Schemas

> Original export design is retained below. Current exports include normalized native `.maus`, coordinate JSON, helper-based AppleScript, and MP4 mouse-activity visualization. The AppleScript artifact embeds the session and invokes the installed Maus native scheduler; the conceptual loop below is not emitted executable code. Native AppleScript compilation and replay still require macOS acceptance.

## Current coordinate export contract

JSON retains the historical `pixel` field name and declares its actual units in
`header.coordinate_space`:

| Target information | Declared units |
| --- | --- |
| Explicit physical Windows display | `physical-pixels` |
| Explicit Quartz display on macOS | `logical-points` |
| Only a stored session header | `recorded-display-units` |

Coordinates include the target's global origin. The exporter does not multiply
macOS global origins by a Retina backing scale, especially across displays with
different scales. Older `.maus` headers contain resolution and origin but no
reliable source-platform marker; consumers must not assume those numbers are
physical pixels. Choosing a live target gives an explicit coordinate convention.
Normalized native `.maus` and embedded AppleScript session data remain portable.

The generated AppleScript requires the installed Maus CLI on macOS. It uses that
native scheduler for down/drag/up/modifiers and cleans up its temporary embedded
session; it does not invent System Events mouse-down/drag commands. Compilation
and real replay are separate macOS acceptance checks.

## MP4 reference-canvas export

**File → Export → MP4 visualization** renders the recorded mouse activity onto a
neutral grid canvas at 1280 × 720 and 30 frames per second. The video shows the
recent path, cursor position, click/release rings, held buttons, modifiers, and
elapsed time. It contains no desktop footage, screenshots, or audio. Its caption
identifies it as a reference canvas.

The full normalized coordinate extent maps to the chosen canvas dimensions.
Choose dimensions with the recording's aspect ratio when preserving the shape
of its screen-space path matters. The selected live display does not change this
visualization's canvas. Recorded positions are sampled without inventing motion
between them; events shorter than a frame can share a rendered frame.

The command line also accepts explicit dimensions and frame rate:

```sh
uv run --no-sync maus export session.maus --format mp4 --out mouse.mp4 --width 1280 --height 720 --fps 30
```

Width and height must be even integers from 16 through 4096. Frame rate must be
an integer from 1 through 120. Output uses H.264 video in an MP4 container, with
`floor(duration_ms × fps / 1000) + 1` frames to include the final event state.
Encoded duration is therefore at most one frame longer than the source; the
final state is placed within one frame of its source time. An empty zero-duration
session produces one frame.

Rendering and encoding run in the desktop's worker. Progress counts frames
submitted to the encoder, followed by finalization and full decoder verification.
**Stop** cancels desktop export; Ctrl+C cancels command-line export. A temporary
sibling file is published only after verification, so cancellation or an encoder
failure before publication preserves an existing destination. The session is
unchanged. Installed FFmpeg and a Latin font are required; the declared
`imageio-ffmpeg` platform package supplies the encoder without a runtime download.

Other command-line formats use the same `export` command with `--format native`,
`json`, or `applescript`. AppleScript accepts `--maus-executable` for the helper
path and `--display` for its target display identifier.

## Overview

Defines supported export targets and schema requirements for converting `.maus` data to automation formats.

## AppleScript Export

- Goal: Emit a sequence of UI actions equivalent to `.maus` events
- Structure: ordered commands with delays based on event time deltas

Example (conceptual):

```applescript
-- Generated from .maus
set lastTime to 0
repeat with e in events
  set delta to (e.time - lastTime)
  delay (delta / 1000)
  if e.action.type is "click" then
    -- click at e.pixel.x, e.pixel.y
  end if
  set lastTime to e.time
end repeat
```

Validation:

- Ensure monotonic time; no negative deltas
- Map grid/normalized to pixel coordinates using recorded resolution

## JSON Export

- Goal: Interoperable event sequence for external tools

Schema:

```json
{
  "header": { "version": "1.0", "resolution": [width, height] },
  "events": [
    { "time": 1234, "pixel": {"x": 100, "y": 200}, "type": "click", "button": "left", "modifiers": [] }
  ]
}
```

Validation:

- Times ms from start; non-negative
- Pixel coordinates within resolution bounds

## Related

- Plugin API: [./Plugin-API.md](./Plugin-API.md)
- File Format: [./File-Format.md](./File-Format.md)
