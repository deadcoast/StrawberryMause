# File Format (.maus)

## Current implementation

The Python and TypeScript readers accept `.maus` 1.0 and its 1.0.0 spelling.
Times and duration are nonnegative integers; stored coordinates are normalized
0–1 values. Supported actions are `click`, `drag`, `release`, and `move`; buttons
are left, right, and middle; modifiers are shift, ctrl, alt, and cmd. The optional
display origin defaults to (0, 0). Integer values stay within JavaScript's exact
range for interchange. Unknown fields, duplicate event IDs, invalid numbers,
and out-of-order event arrays are rejected. Optional checksums are verified when
present; the current readers remain the executable contract.

Header resolution/origin describe the recorded display reference, whose original
platform units cannot always be inferred. A live native target selects the actual
playback/export units. The normalized `.maus` coordinate contract is unchanged.

The simplified original design example below preserves its source wording and
placeholders. It is not a literal valid session fixture. Current workflows are
in [the editing guide](../../user/Editing-Guide.md).

## Overview

`.maus` stores captured mouse event timelines in a portable, editable format.

## Structure (simplified)

```json
{
  "header": {
    "version": "1.0",
    "created": "timestamp",
    "duration": "total_ms",
    "resolution": [width, height]
  },
  "events": [
    {
      "id": "uuid",
      "time": 1234,
      "grid": { "x": 0.42, "y": 0.67 },
      "action": { "type": "click|drag|release", "button": "left|right|middle", "modifiers": [] }
    }
  ],
  "metadata": { "tags": [], "description": "", "author": "" }
}
```

- Times are in milliseconds from start.
- Grid coordinates are normalized (0–1) for resolution independence.

## Compatibility

- Read/write by StrawberryMaus timeline editor.
- Import/export to JSON for cross-platform workflows.

## Best Practices

- Keep descriptive metadata for complex sessions.
- Version files per milestone; see versioning tips in the architecture docs.

## Related

- Architecture spec: [../../sys-architecture.md](../../sys-architecture.md#file_format_spec)
- Timeline editor: [../modules/BerryTimeline-Guide.md](../modules/BerryTimeline-Guide.md)
