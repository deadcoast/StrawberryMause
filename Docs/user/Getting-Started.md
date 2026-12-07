# Getting Started

## Launch

From the checkout, synchronize the uv environment and open the desktop app:

```sh
uv sync --locked
uv run --no-sync maus gui
```

The local desktop backends target Windows and macOS. On macOS, configure
[Input Monitoring and Accessibility](Installation-Permissions.md) for the app or
launcher you actually use. Missing native access is reported as an error.

## Record your first session

1. Choose the target display in the toolbar.
2. Select **Record**, make a short click-and-drag gesture, then select **Stop**.
3. Select a node in BerryTimeline. Drag it to change its time, or use the
   properties panel and **Apply event**.
4. Select **Save** and choose a `.maus` file.
5. Select **Open** to reopen that file and inspect the same timeline.
6. Prepare the target application, then select **Play**. Playback sends real input.
   Space pauses/resumes; Escape stops and releases input owned by StrawberryMaus.

## Overlay

Enable **Overlay** to see positions on the selected display. **Grid** and
**Opacity** adjust visibility. **Edit on overlay** makes event nodes draggable;
recording and playback switch the overlay back to click-through operation.
The overlay does not take screenshots.

## Continue

[Recording](Recording-Guide.md), [editing](Editing-Guide.md),
[playback](Playback-Guide.md), and [recovery](Troubleshooting.md#recording-recovery)
cover the full local workflow. Original design guides remain under
[project_design](../project_design/architecture/INDEX.maus.md).
