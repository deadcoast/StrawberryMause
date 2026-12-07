# Editing Guide

Stop recording or playback before editing. Paused playback retains its current
input state, so stop it before changing the session.

## BerryTimeline

The three tracks represent left, right, and middle mouse buttons. Click a node
to select it; Ctrl-click or Command-click toggles individual nodes. Shift-drag
makes a selection rectangle. Drag selected nodes horizontally to request one
undoable time change. Clicking alone never snaps or moves a node.

Choose a visible window of **1s, 5s, 10s, 30s, 1m, or 5m**, or use **+ / −** while
the timeline has focus. The wheel pans through time; the scrollbar changes the
visible range. Click the ruler or empty timeline to seek. Left/Right arrows
select and seek to the previous/next event. **Snap** sets the time interval;
choose **Snap off** to move without that alignment.

Tab/Shift+Tab traverse nodes, leaving the timeline at either end. Ctrl+Left/Right
(Command on macOS) nudges the selected group by 1 ms; Shift+Left/Right uses 100 ms.
These fixed steps preserve relative timing and do not use the mouse-drag Snap value.

## Event properties

Select one event, adjust its time in milliseconds, action, button, modifiers,
or normalized X/Y coordinates, and select **Apply event**. X and Y range from
0 to 1 within the chosen display. A `click` is mouse-down; pair it with a
`release` when designing a complete click.

Enter on a selected timeline node focuses Properties. Escape cancels unapplied
property changes and returns to the timeline, or cancels a drag before release.

**Edit → Insert event** adds an event at the current position. **Delete selected**
or Delete removes selected events. Undo/Redo use the platform's standard keys:
Ctrl+Z / Ctrl+Y on Windows and Command+Z / Shift+Command+Z on macOS.

## BerryWindow

Enable **Overlay**, then **Edit on overlay**. Drag a visible event node to change
its normalized screen position. The change is submitted on release. **Grid** and
**Opacity** affect feedback, not captured data. Input operations make the overlay
click-through; stopping returns control to editing.

**View → High contrast** uses black/white timeline and overlay marks. Filled and
hollow circles, diamonds, and plus signs distinguish press, release, drag, and move
without depending on color; square frames identify selected events.

**View → Node size** adjusts the diameter from 8 to 20 logical pixels (12 by
default), and **View → Path width** adjusts connecting strokes from 1 to 4 pixels
(1 by default). The settings affect the timeline and overlay; larger nodes have
larger hit targets. These presentation choices last for the current application
session and do not alter recorded coordinates or timing.

## Save

**Save** updates the current `.maus` file; **File → Save as** preserves a separate
version. Open/new/close operations ask how to handle unsaved edits. See
[advanced editing](Advanced-Editing.md) for scaling, spacing, and merging, and
[playback](Playback-Guide.md) to verify the result.
