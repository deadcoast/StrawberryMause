# Recording Guide

Choose a target display before recording. **Record** starts native observation;
**Stop** or **Finish recording** finishes the session. Ctrl+R on Windows or
Command+R on macOS toggles recording. Stop the recording before editing it or
starting another operation.

**Pause recording** temporarily excludes input without ending the session. If a
mouse button is held, recording continues through its release before pausing; the
status shows that it is waiting for the gesture to finish. **Resume recording**
also waits for buttons pressed during the pause to be released. This keeps partial
gestures from crossing the pause boundary. Effective paused time is removed from
the saved timeline, and no press or release events are invented. A duration limit,
when supplied through the API, still measures wall time. **Stop** finishes from
either state; any incomplete gesture is reported for review.

## Captured data

The session stores mouse-down (`click`), held motion (`drag`), mouse-up
(`release`), and free motion (`move`), plus left/right/middle button, modifier
state, normalized coordinates, and elapsed milliseconds. Timestamps use a
monotonic clock. Only events within the selected display enter that session.
Keyboard text and screenshots are not recorded.

BerryTimeline receives incremental batches. The overlay stays click-through;
presses produce brief ripples, and bounded paths show observed drags separately
for each button. Native denial, a disabled event
tap, queue overflow, or another capture failure is surfaced explicitly; no
synthetic fallback makes it look successful.

The live timeline advances by one visible time window when the recording reaches
its edge. It retains a bounded preview while the complete captured session stays
in the recording worker and recovery journal; stopping restores the full timeline.
Existing marks are cached between new batches to avoid repainting their history.

## Save and recover

After stopping, review and **Save** the `.maus` session. Recording recovery
journals are retained locally for interrupted or unsaved work. **File → Recover
recording** opens the recovery folder; inspect recovered content and save it to
a new session file. See [recovery details](Troubleshooting.md#recording-recovery).

## Command line

```sh
uv run --no-sync maus record --duration 5 --out recording.maus
uv run --no-sync maus validate recording.maus
```

`--duration 0` records until Ctrl+C. `--display` selects a native display ID.
`--demo` is an explicit synthetic example generator and needs no capture permission.
The old `--capture auto` spelling now requires native access just like `real`.

[Permissions](Installation-Permissions.md) · [Editing](Editing-Guide.md)
