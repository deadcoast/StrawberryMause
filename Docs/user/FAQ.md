# FAQ

## Which platforms are supported?

Native desktop backends are implemented for Windows and macOS. Linux supports
portable data and offscreen tests, not native mouse capture/playback. macOS native
acceptance requires macOS execution and remains separately tracked in PACER.

## Which permissions are needed?

macOS capture uses Input Monitoring; playback uses Accessibility. The current
overlay draws its own markers without screen recording. See
[Installation and Permissions](Installation-Permissions.md).

## What is saved?

A `.maus` file stores elapsed mouse events, normalized coordinates, display
geometry, and metadata. It does not contain screenshots or typed keyboard text.
Recordings and recovery journals stay local; review them before sharing.

## Can I recover interrupted work?

Use **File → Recover recording** for local journals, inspect the recovery
observations, and save a new session. See [recovery](Troubleshooting.md#recording-recovery).

## How accurate is playback?

Events use millisecond timestamps and a monotonic scheduler. Native target response
and the source performance budgets require measured acceptance; portable tests
alone do not prove those budgets.

## What happened to the research concepts?

The original scientific/documentation concepts and cloud collaboration roadmap
are retained. The [research guide](../../research/README.md) distinguishes them
from the local application. Their names and source meaning have not been erased.
