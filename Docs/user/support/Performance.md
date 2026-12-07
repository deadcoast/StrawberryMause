# Performance Tuning

## Current controls

Turn off the overlay grid or hide the overlay to reduce visual work. The timeline
renders a bounded visible sample for dense sessions and accepts incremental capture
batches. Capture overflow is an explicit failure; events are not silently dropped
to make a throughput result look successful.

Opening a saved session validates events incrementally into compact storage.
Recording recovery also keeps compact storage and reports damaged or reordered
records. Both paths preserve the original file until you explicitly save a result.

The desktop currently has no Debug/FPS panel, capture-buffer setting, or grid-density
slider. Preserve a reproducing session and report OS, display arrangement, duration,
and observed error when performance becomes a problem.

## Retained acceptance targets

The original design targets remain:

- Capture rate: at least 120 Hz.
- Capture-to-display latency: below 10 ms.
- Memory: below 100 MB for approximately one hour of recording.
- CPU: below 5% during capture.

These are requirements, not verified guarantees. PACER carries the measured evidence
and open platform/performance acceptance. Earlier requestAnimationFrame and browser
monitoring proposals are historical implementation guidance.

[Original performance specification](../../sys-architecture.md#performance_specs)
