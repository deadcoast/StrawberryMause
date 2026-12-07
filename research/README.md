# Retained MAUS research

These sources preserve the unfinished documentation, indexing, mathematical,
and physics-inspired concepts in the original project. PACER requirement
`OGM-027` records their retained status; `PAC-010` tracks this relocation.
They are outside the installed mouse application. No scientific implementation,
working end-to-end research runtime, or native application acceptance is claimed.

The relocation preserves source names and bodies except for Python imports that
must follow their new locations. Historical design documents, including the old
source-tree drawing, retain their original meaning. Use the root PACER overlord
to locate the current assets and follow their IDs through relocation notes.

| Previous location | Current location |
| --- | --- |
| `src/maus/python/core/{calabi_yau,manifold,qprocessor}.py` | `python/core/` |
| `src/maus/python/analysis/morphogenic_analysis.py` | `python/analysis/morphogenic_analysis.py` |
| `src/maus/python/mixers/` | `python/mixers/` |
| `src/maus/python/navigation/` | `python/navigation/` |
| `src/maus/ts/` | `ts/` |
| `src/maus/rust/` | `rust/` |
| `src/theory/` | `theory/` |
| `src/maus/config/` | `config/` |

The Python manifold/navigation experiments reference NumPy, which is not a mouse
application dependency. Navigation also references the retained installed
`maus.python.core.neural_symbolic_reasoner` utility. The TypeScript experiments
reference Node APIs, `chokidar`, and `lz4`; quantum search references absent local
modules including `qprocessor`, `quantum_bit`, and `search_results`. Rust sources
have no complete Cargo project. Configuration manifests and theory are historical
design inputs, not validated runtime configuration. Installing dependencies alone
does not complete missing symbols, placeholder behavior, or acceptance evidence.

Working AST comparison, Bayesian tag classification, and semantic configuration
analysis remain under `src/maus/python/`. The reasoner retains unfinished document
synthesis, causal, and goal-inference APIs; its resource repair verifies only the
existing Bayesian augmentation. Those scaffolds have not become completed features.

The packaged Bayesian model at `src/maus/resources/bayes_tags.json` is initially a
byte-identical copy of `build/models/bayes_tags.json`: SHA-256
`470898606b4e228f8b10f192ecf9fd91754a11c01d043e15a29a472db794d2ac`, 19 training
documents and 7,273 vocabulary entries. The historical `src/build/models` copy
contains no training documents and has SHA-256
`eb280e62b01f88450008de3d0654695e469fd13cb96227a42df8f80b18ec8be0`.
Both historical files are preserved. `scripts/seed_bayes.py` explicitly regenerates
the package resource from this checkout's tagged `Docs/`; application use neither
trains from the current directory nor writes models into the installation.
