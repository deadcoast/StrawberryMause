# Security and Privacy

## Current local data

Saved `.maus` sessions contain mouse actions, elapsed timestamps, normalized
coordinates, display geometry, and metadata. Recovery journals retain validated
recording data locally. The overlay draws feedback; it is not a saved screenshot.
Keyboard characters are not recorded. The application does not upload recordings.

Users choose session save locations. Review metadata and action sequences before
sharing files, and choose storage appropriate to their sensitivity.

## Native access

macOS capture uses Input Monitoring and playback uses Accessibility. Windows
injection follows OS privilege restrictions. The app reports denial and capture
loss explicitly. See [Installation and Permissions](../Installation-Permissions.md).

## Distribution design

The original enterprise design calls for signing/notarization, sandbox assessment,
and permission-change audit trails. Those are retained requirements, not a claim
that this source checkout ships signed/notarized bundles or an enterprise audit UI.
See the [file contract](../../project_design/reference/File-Format.md).
