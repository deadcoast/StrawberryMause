# Playback Guide

Playback sends real mouse input to the selected display. Open or record a session,
prepare the target application, choose speed and loop settings, then select
**Play**. The overlay is optional feedback; enabling it is not a prerequisite
for input delivery.

## Controls

- **Play / Pause / Resume**, or Space, controls the current run.
- **Stop**, or Escape, ends playback and releases input owned by StrawberryMaus.
- Speed choices are 0.25×, 0.5×, 1×, 2×, and 4×; choose before starting.
- **Playback → Set range** chooses a range; **Use full session** clears it.
- **Loop** repeats the configured run. Stop ends repetition.

Pausing freezes progress and preserves held playback input. Editing, starting a
new recording, changing speed, and changing loop settings are disabled while
paused. Resume continues the same run; Stop releases its input ownership.

Playback maps normalized positions into the chosen native display. A `click`
is a down event, `release` is up, and `drag` is held motion. Permission or native
injection failures stop the run and report the problem. OS submission does not
prove the receiving application performed its intended action.

## Check without input

```sh
uv run --no-sync maus play recording.maus --dry-run
```

This schedules and logs events without native injection. Remove `--dry-run` for
real playback. `--speed`, `--start-ms`, `--end-ms`, `--loop`, and `--display`
select command-line playback options.

## Verification

Begin with a short sequence and a lower speed. Confirm the selected display,
application window positions, and modifier/button sequence. Real response timing
varies with the OS and target application; millisecond timestamp storage is not
a claim of verified millisecond delivery accuracy.

[Permissions](Installation-Permissions.md) · [Troubleshooting](Troubleshooting.md)
