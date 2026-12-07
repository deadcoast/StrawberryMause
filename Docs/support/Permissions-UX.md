# Permissions UX

Current user instructions are in
[Installation and Permissions](../user/Installation-Permissions.md).

macOS capture checks Input Monitoring for a passive listen-only tap. Playback
checks Accessibility and permission to post events. The app reports denial and
provides manual System Settings guidance; it does not claim automatic permission
grants or substitute synthetic events. The current overlay needs no Screen
Recording access because it draws its own grid and event markers.

Windows native failures include input injection blocked by integrity-level
restrictions. Those failures must be reported without claiming successful playback.

The old capture spellings `auto` and `real` both require native success.
`--capture stub`, or the current `maus record --demo`, explicitly requests
synthetic data for testing only.

The original permission-flow ambitions are retained in the
[support design](../user/support/Permissions-UX.md); their status belongs in PACER.
