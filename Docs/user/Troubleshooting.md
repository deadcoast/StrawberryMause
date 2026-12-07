# Troubleshooting

## Permissions

On macOS, grant **Input Monitoring** for capture and **Accessibility** for playback
to the actual app/launcher identity, then restart it when needed. Screen Recording
is not used by the current overlay. On Windows, native playback can fail when the
target has higher privileges or is outside the normal interactive desktop.

Missing Quartz, denied permissions, disabled taps, and native injection failures
are errors. A generated example is never evidence that those checks passed.
See [Installation and Permissions](Installation-Permissions.md).

## Display alignment

Select the intended display before recording or playback. Reopen the app after
changing display topology or scaling if its native and Qt display descriptions
cannot be matched. The Windows backend uses physical desktop coordinates; macOS
uses Quartz global logical coordinates with backing scale recorded separately.
The `.maus` positions are normalized, so a different target display changes the
absolute destination. The overlay has no screenshot-based calibration control.

## Recording recovery

Use **File → Recover recording** to browse the local recovery folder and open a
`.maus-journal`. The reader reports incomplete or damaged records and recovers
only content it can validate. Review its observations, then save the recovered
session under a new `.maus` filename. A recovery journal is not the same as a
successfully completed native recording.

## Invalid files

Use `uv run --no-sync maus validate recording.maus` for a focused validation
error. Unknown fields, invalid versions, duplicate IDs, non-finite numbers, and
out-of-order events are rejected. Failed opens preserve the current session;
failed saves preserve the previous destination. Keep the original file while
investigating format or migration issues.

## Playback and performance

Stop paused playback before editing; it may still own held input. Escape stops
playback. If cleanup fails, the error remains visible rather than claiming all
input was released. Reduce speed and verify the target application for response
mismatches. An overflow or capture loss is reported; it is not hidden by dropping
events or filling in guessed samples.

Source CPU, memory, latency, and long-session goals remain acceptance targets.
There is no user-facing Debug/FPS mode or adjustable capture-buffer control in
the current desktop. Include OS, display/scaling arrangement, the exact error,
and a small nonsensitive `.maus` reproducer when reporting a problem.
