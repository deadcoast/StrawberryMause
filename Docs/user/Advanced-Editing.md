# Advanced Editing

## Batch timing

Select several timeline nodes with Shift-drag or Ctrl/Command-click.
**Edit → Scale selected times** changes timing around the first selected event.
**Edit → Space selected events** redistributes selected nodes at an explicit
interval. Group moves, scaling, spacing, deletion, and merging are undoable.

When a newly edited time collides with an existing event, the editor advances
that changed event by the smallest available millisecond and records an
observation. Existing simultaneous events loaded from a session remain intact.
Timing collisions and overlapping mouse gestures are separate concerns. Merge
previews can also apply an explicit gesture policy, described below.

## Merge and metadata

**Edit → Merge sessions** combines another valid session into the current single
timeline. Choose **Append**, **Align session starts**, or **Align time anchors**.
The source anchor initially uses the first incoming event's time; the target
anchor uses the selected target event or current playhead. Both millisecond
values can be edited or copied from event properties. Their difference becomes
the incoming session's offset. An offset that would put an incoming event before
zero is rejected.
Review collision observations: existing events keep their times, while incoming
events at occupied timestamps may move by the smallest available millisecond.

The merge preview offers three gesture decisions:

- **Keep all** retains incoming events and reports overlaps.
- **Keep longest** retains the longer complete same-button gesture when gestures
  overlap. Equal priority retains earlier source order.
- **Prefer incoming session** retains the incoming gesture when it conflicts with
  a complete gesture from the current session. This preference uses which file
  was merged, rather than guessing edit history from event timestamps.

A complete gesture has a press, zero or more held-motion events, and a release.
Holding different buttons at the same time is legitimate and does not trigger
these policies. Decisions preserve unrelated events and never manufacture mouse
events. If a source already has repeated same-button presses or incomplete
gestures whose ownership is ambiguous, the preview reports that limitation and
leaves unsupported data unchanged. Inspect remaining diagnostics before playback.

Applying a merge and its conflict decisions is one undo step. Removal decisions
are appended to the resulting session description. Both source files stay intact.
The original design permits merging into a single track or layered tracks; this
implementation uses a single track.

**Edit → Session details** edits tags individually and changes the description,
while retaining the author. Commas and whitespace inside an existing tag remain
part of that tag. Enter in the new-tag field adds the tag without closing the
dialog. Metadata changes are undoable.

Use **File → Save as** to choose a separate document, or **File → Save named
version** to create a milestone file that refuses to overwrite an existing file.
Review the resulting order, display geometry, and button-down/up sequence before
playback.

## Interchange

`.maus` is the native portable session format. See the
[export reference](../project_design/reference/Export-Schemas.md) for additional
formats and their limits, and the [data integrity design](../project_design/reference/Data-Integrity-Versioning.md)
for the retained versioning intent.

**File → Export** provides native `.maus`, JSON coordinates, AppleScript, and an
MP4 mouse-activity visualization on a reference canvas.
JSON declares whether its coordinates are physical pixels, logical points, or
unknown recorded-display units. Its historical `pixel` field name is not a license
to assume physical pixels. AppleScript requires the installed Maus CLI on macOS;
review the generated helper path and native permission requirements before use.
The MP4 contains the recorded mouse overlay on a neutral canvas, without desktop
footage. The [export reference](../project_design/reference/Export-Schemas.md)
describes its frame timing, dimensions, cancellation, and command-line options.
