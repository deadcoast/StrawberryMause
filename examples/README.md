# StrawberryMaus Examples

Generate a labeled synthetic session to inspect the format without native input:

```sh
uv sync --locked
uv run --no-sync maus record --demo --duration 0.3 --out examples/out.maus.json
uv run --no-sync maus validate examples/out.maus.json
uv run --no-sync maus summary examples/out.maus.json
uv run --no-sync maus play examples/out.maus.json --dry-run
```

`--demo` is explicit synthetic data. It does not exercise native capture or prove
permissions. `--dry-run` schedules and logs without posting mouse input.

To record an actual five-second session on Windows or macOS:

```sh
uv run --no-sync maus record --duration 5 --out examples/recording.maus
```

Use `--display` to select a native display ID. Prepare the receiving application
before real playback, and keep Escape available to stop it. See
[permissions](../Docs/user/Installation-Permissions.md) and
[playback](../Docs/user/Playback-Guide.md).
