# Accessibility Guidance

## Current desktop controls

Tab/Shift+Tab move between standard controls. Inside the focused timeline they
select the next/previous node; Tab after the last node and Shift+Tab before the
first return to the surrounding controls. Left/Right also select and seek to
adjacent nodes; +/− changes zoom. Ctrl+Left/Right nudges selected times by 1 ms;
Shift+Left/Right nudges by 100 ms. On macOS the fine modifier is Command, following
Qt's platform mapping. Nudging preserves the selected events' relative intervals
and stops at time zero; the mouse-drag Snap setting does not alter keyboard steps.

Enter on a selected node focuses its Properties time field. Tab reaches the other
properties and **Apply event** commits them. Escape discards unapplied property
changes and returns focus to the timeline; it also cancels an active node drag.
Space pauses/resumes playback, and Escape stops playback while input is active.
See [the current shortcuts](../../project_design/keybinds/Keybinds.md).

The overlay is click-through during input operations. **Edit on overlay** enables
spatial dragging after stopping. Nodes have 12-pixel-radius overlay hit targets.
Text labels and the properties panel identify button/action state alongside shape:
filled circle for press, hollow circle for release, diamond for drag, and plus for
free motion. Selected nodes have an additional square frame. A dotted border marks
timeline keyboard focus, and its accessible name describes the navigated event.

## Contrast and display scaling

**View → High contrast** provides a black timeline with white marks and labels.
Overlay marks use opaque white with black outlines to remain visible over light
and dark windows. Shapes and selection frames remain distinct in either mode.
The opacity slider is disabled while high contrast is active; disabling high
contrast restores the selected opacity. The overlay background remains transparent.
**View → Node size** and **View → Path width** adjust visual size and stroke within
the application session. Hit targets expand with larger nodes; selected frames
and hollow/filled action shapes remain distinct.

The Windows native frontend maps overlay geometry in physical desktop pixels,
including display origins. Control sizes, dialog layouts and fonts scale from
device-independent units at each window's DPI. The retained Qt frontend uses Qt
logical geometry. The original CSS-pixel wording belongs to the earlier browser
design. Synthetic 100%, 150% and 200% DPI tests verify scaling and preserve entered
dialog values; they do not prove physical mixed-DPI behavior.

## Windows assistive technology

Native controls expose their names and standard Windows control patterns.
The timeline and overlay provide UIAutomation names, exact event descriptions,
selection and Properties actions. Their accessible child lists represent the
bounded displayed view; keyboard navigation continues through the complete
session. Off-viewport UIAutomation item realization is not implemented. The
read-only surface value reports the complete source count, selected count and
position. Moving accessibility focus does not change the selection.

Accessibility actions queue to the UI thread. Rebuilding, stale or destroyed event
providers reject edits, and paused playback keeps editing disabled. The Windows
UIAutomation client has been checked against hidden owned windows and the actual
native host, including command delivery, names, exact values and cleanup.
Narrator usability, physical pointer interaction and mixed-DPI acceptance remain
separate checks; these tests do not certify VoiceOver behavior.

[Timeline guide](../../project_design/modules/BerryTimeline-Guide.md) ·
[Overlay guide](../../project_design/modules/BerryWindow-Guide.md)
