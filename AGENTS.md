# StrawberryMaus development through PACER

Read [.PACER/README.md](.PACER/README.md) and [.PACER/AGENTS.md](.PACER/AGENTS.md)
before source work. Their rules govern this repository. The four canonical
registers live at the repository root; `.PACER/TEMPLATES/` remains the original
format reference. The user explicitly authorized the comprehensive rebuild in
`NDL-001`; execution does not need another general planning approval.

The active task is **StrawberryMauseWin source review and implementation**.
Trace requirements through the actual source, identify concrete defects and
unfinished behavior, pace the findings, and implement their corrections. Passing
tests or producing an artifact is a checkpoint, not evidence that this source
review is finished. When the current queue is exhausted, review the remaining
source paths and populate the next concrete code tasks.

The user explicitly excluded live testing, native input checks, and macOS
development from this work. Use code inspection and isolated regression tests;
do not launch the desktop, install input hooks, inject input, or conduct desktop
acceptance trials. Retain legacy source and later roadmap records. Historical
release/approval criteria are not prerequisites for Windows source work, reasons
to stop that work, or recurring requests to the user. Default pytest excludes
`macos_legacy`; select source-only tests for the current review.

Start by querying state, then follow the relevant IDs:

```powershell
python scripts/pacer.py ready
python scripts/pacer.py health
python scripts/pacer.py active
python scripts/pacer.py query --status DOING --fields ID,Title,Status,BlockedBy
python scripts/pacer.py query --status REVIEW --fields ID,Title,Status,BlockedBy
python scripts/pacer.py query PAC-003 --fields ID,Status,DoD,Instructions,ValidationCriteria
python scripts/pacer.py query --path src/maus/python/core/event_pipeline.py
python scripts/pacer.py impact OVR-001
```

An empty `ready` result means no unblocked TODO task; it does not mean all paces
are complete. Resume applicable DOING work and resolve REVIEW work before
concluding that the task register is finished. Pending approval and blocked tasks
remain open. Requirement blockers must also be acyclic: a deferred platform must
not indirectly block the approval that enables its own development.

Use `--fields '*'` only for specific rows whose complete context is needed.
Requirements and task status belong in PACER, not parallel markdown task lists.
Original design documents retain their source meaning; PACER links each
requirement to its implementation and actual acceptance evidence.

Mutation commands use a single applying writer and validate before writing:

```powershell
python scripts/pacer.py transition PAC-003 --status DOING --note "Beginning contract regression tests"
python scripts/pacer.py register path/to/existing-file.py --purpose "Specific responsibility" --pac PAC-003 --ogm OGM-004 --ndl NDL-001
python scripts/pacer.py sync
python scripts/pacer.py validate
```

Register newly created source as part of the same change. `sync` refreshes
registered public symbols and static import edges; it does not infer unbuilt
requirements or certify working behavior. Python uses AST discovery; other
languages use conservative lexical discovery and require manual interface review.
No automatic deletion or ID renumbering is permitted. Deleted symbols stay
registered with `#dead`. Use `note --field PreviousAttempts` for failed approaches
and `note --field LearningNotes` for durable task learning.

One applying writer owns register changes. Delegated workers, when used, receive
filtered rows and return proposed changes/evidence to that writer. Do not mutate
the registers concurrently. If a writer is interrupted, inspect `.pacer-write.lock`
and its process before removing a stale lock.

Preserve incomplete source and intentional product terminology. Never make
synthetic capture look like native success, label mocked platform tests as native
acceptance, or mark a requirement complete without evidence. Windows execution
does not prove macOS behavior. Retain historical evidence and deferred macOS
requirements without presenting their deferral as failed Windows acceptance.
