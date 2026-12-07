# LANG-OVERVIEW

## Quick Look

- **What it does**: Capture macOS mouse events → map to a mathematical grid → serialize to `.maus` JSON → validate/play back → reason over docs → prepare cross-language analysis/indexing.
- **Languages**:
  - **Python**: End-to-end runtime pipeline, `.maus` data model, macOS capture, CLIs, tests, CI, reasoning (Bayes + Semantic).
  - **TypeScript/JS**: Indexing, graphing, token economy, grid utilities; upcoming `.maus` reader/CLI and analysis.
  - **Rust**: Research/prototype engines; planned `.maus` validator and future high-performance components.
- **Single contract**: `.maus` JSON (see `Docs/reference/File-Format.md`). All languages read/write or analyze this.
- **Try it**:
  - Generate example: `make examples`
  - Capture (stub/auto): `PYTHONPATH=src python3 scripts/capture_pipeline.py --capture auto --out examples/out.maus.json`
  - Validate: `PYTHONPATH=src python3 scripts/maus_validate.py examples/out.maus.json`
  - Playback (log): `PYTHONPATH=src python3 scripts/maus_playback.py examples/out.maus.json`

```mermaid
graph TD
  A[macOS CGEventTap or Stub] --> B[Python EventPipeline]
  B --> C[Mathematic Grid Mapping]
  C --> D[MausDataMap (.maus JSON)]
  D --> E[Validate / Playback (Python CLIs)]
  D --> F[Reasoner (Bayes + Semantic)]
  D --> G[TypeScript Indexing & Analysis CLI (planned)]
  D --> H[Rust Validator / Engines (planned)]
```

---

## End-to-End Workflow (Expanded)

1) Capture (macOS) → Raw Events

- Code: `src/maus/python/platform/macos_capture.py`
- Uses Accessibility permissions and `CGEventTap` when available; otherwise falls back to a stub capture.
- Emits `RawMouseEvent` instances for downstream processing.

1) Transform → Mathematical Grid

- Code: `src/maus/python/core/event_pipeline.py`, `src/maus/python/core/mathematic_grid.py`
- Functions: `pixel_to_normalized`, `normalized_to_grid`, `map_timestamp_to_timeline`
- Maps pixels to normalized coordinates, then to a configurable grid and timeline.

1) Structure → `.maus` Data Model

- Code: `src/maus/python/core/maus_data_map.py`
- Dataclasses: `Header`, `Event`, `Grid`, `Action`, `Metadata`, `MausDataMap`
- Methods: `MausDataMap.to_json()` / `MausDataMap.from_json()`
- Output: portable `.maus` JSON artifact, the cross-language contract.

1) Operate → CLIs (Python)

- `scripts/capture_pipeline.py`: capture (real/stub/auto) → `.maus` file
- `scripts/maus_validate.py`: schema + round-trip validation
- `scripts/maus_playback.py`: time-ordered log playback of events

1) Understand → Reasoning & Analysis (Python)

- Reasoner: `src/maus/python/core/neural_symbolic_reasoner.py`
  - Integrates `BayesianRuleExtractor` (`src/maus/python/analysis/bayesian_extractor.py`)
  - Integrates `SemanticConfigAnalyzer` (`src/maus/python/core/semantic_config.py`)
  - Lazy-trains from `Docs/` and caches `build/models/bayes_tags.json`.

1) Compare Structure → AST Differential (Python)

- Code: `src/maus/python/analysis/ast_diff.py`
- CLI: `scripts/ast_diff_cli.py old.json new.json`
- Computes structural deltas and prioritizes insertions.

1) Quality Gate → CI

- Workflow: `.github/workflows/ci.yml`
- Lint: Ruff; Tests: Pytest; OS: macOS + Ubuntu
- Protects the `.maus` contract and end-to-end pipeline.

---

## Language Roles and Integration

### Python (runtime backbone)

- Capture and pipeline: `platform/macos_capture.py`, `core/event_pipeline.py`, `core/mathematic_grid.py`
- Data contract: `core/maus_data_map.py`
- Reasoning: `core/neural_symbolic_reasoner.py`, `analysis/bayesian_extractor.py`, `core/semantic_config.py`
- CLIs: `scripts/capture_pipeline.py`, `scripts/maus_validate.py`, `scripts/maus_playback.py`, `scripts/ast_diff_cli.py`
- Tests: `tests/` cover data model, pipeline, reasoner, CLIs
- CI: ensures lint/test coverage and artifact stability

### TypeScript/JavaScript (indexing, analysis, UX engines)

- Core utilities and engines:
  - `src/maus/ts/core/base_index.ts`: content index with Merkle tree and integrity checks
  - `src/maus/ts/core/grid_coordinates.ts`: 3D grid coordinate system and pathfinding
  - `src/maus/ts/engines/token_economy.ts`: token accounting and optimization primitives
  - `src/maus/ts/engines/omega_point_convergence.ts`: conceptual convergence engine (placeholders)
  - `src/maus/ts/js/*`: conceptual prototypes (awareness, reality warping, token optimizer)
- Planned immediate integration:
  - Add a `.maus` TypeScript schema (`types`) and reader utility
  - Create a small CLI (Node) to load `examples/out.maus.json`, validate, and summarize
  - Add unit tests and wire into CI (Node setup + test job)

### Rust (research / future performance components)

- Prototypes: `src/maus/rust/*.rs` (e.g., `holographic_memory.rs`, `akashic_records_interface.rs`)
- Planned immediate integration:
  - Define `.maus` structs with `serde` and a minimal `maus-validate` CLI
  - Add a separate CI job to build and run the validator on `examples/out.maus.json`
  - Optional: `pyo3` or subprocess bridges for high-performance paths later

---

## The `.maus` Data Contract

- Spec: `Docs/reference/File-Format.md`
- Produced by Python, consumed across languages

Example (truncated):

```json
{
  "header": {
    "width": 1440,
    "height": 900,
    "grid": [48, 27],
    "scale": 1.0,
    "timestamp": 1730000000
  },
  "events": [
    {
      "t": 0.0123,
      "x": 0.42,
      "y": 0.37,
      "grid": [20, 10],
      "type": "move",
      "mods": { "shift": false, "ctrl": false, "alt": false, "cmd": true }
    }
  ],
  "metadata": { "source": "stub", "version": "1.0" }
}
```

---

## Development Workflow

Setup

- `python -m venv .venv && source .venv/bin/activate`
- `pip install -r requirements.txt` (or via `pyproject.toml`)

Core commands

- Lint: `make lint`
- Test: `make test`
- Examples: `make examples`
- Capture (stub/real):
  - `PYTHONPATH=src python3 scripts/capture_pipeline.py --capture auto --out examples/out.maus.json`
- Validate / Playback:
  - `PYTHONPATH=src python3 scripts/maus_validate.py examples/out.maus.json`
  - `PYTHONPATH=src python3 scripts/maus_playback.py examples/out.maus.json`

TypeScript (planned)

- Initialize `node` workspace; add tests and CLI for `.maus`
- Add CI job for Node: install, build, test, run CLI against `examples/out.maus.json`

Rust (planned)

- Create a small crate for `.maus` model + CLI validator
- Add CI job: `cargo build && cargo test && cargo run -- examples/out.maus.json`

---

## Oathkeeper Standards Mapping

- **ACADIA**: This document and `Docs/` are updated alongside implementations.
- **SLOTH**: Prefer complete integrations (capture → JSON → tools/tests/CI) over isolated snippets.
- **GLUTTONY**: Keep modules focused (capture, grid, data, reasoner, CLIs, indexing).
- **WRATH**: Integrate safely; avoid duplicate functionality; formalize contracts (`.maus`).

---

## Roadmap: Cross-language Interop

1) TypeScript `.maus` reader/CLI + tests + CI integration (shortest path to cross-lang proof).
2) Rust `.maus` validator with `serde` + CI job.
3) Bridge reasoner outputs into TS indexing (e.g., tags/constraints to influence graphs).
4) Optional Python↔Rust via `pyo3` for high-throughput paths.

Most important next step: Implement the TypeScript `.maus` reader + CLI with tests and add it to CI.
