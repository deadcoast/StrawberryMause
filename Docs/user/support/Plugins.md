# Plugins and Extensions

## Current extension contract

The local extension implementation accepts declarative JSON manifests with a name,
version, compatible app/schema versions, priority, capabilities, and hook operations.
Directory loading requires explicit host opt-in. Unsupported capabilities and
incompatible versions produce diagnostics.

Supported operations include button filtering before capture, adding tags,
mirroring normalized X/Y coordinates, scaling playback time, compressing stationary
samples, and choosing a built-in export format. Hooks are pre-capture, post-capture,
pre-playback, and export. Review any enabled transformation before using its result.

The restricted interpreter does not load arbitrary Python/JavaScript plugins,
perform network operations, or grant plugin filesystem access. Enabling a manifest
directory permits the host to read bounded manifest files, not to execute their
contents as code. Runtime errors are reported and invalid outputs are not adopted.

## Retained extension design

The original project also describes general-purpose processors, playback modifiers,
and custom exporters registered by name/priority. The current declarative operations
implement a limited local subset; the broader plugin API remains design intent.
See the [original plugin reference](../../project_design/reference/Plugin-API.md)
and [architecture scope](../../sys-architecture.md#extension_capabilities).
