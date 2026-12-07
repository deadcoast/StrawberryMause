PAC043 diagnostic repair source verification

Scope: Python source repair, journal recovery and storage boundaries only. No
desktop, native input, native renderer or macOS execution.

Preserved baseline: `pac043-integrity-before.py`, SHA256
`058411e4a64a6f117458a9da79e820fb99ddacdf2c523fddd7abe12ef4d71046`.

Initial regression result: 7 failed, 11 passed in
`tests/test_integrity_stream.py` against the preserved implementation. Six chunk
cases (1, 2, 3, 7, 64, 65536) failed because `read_text` requested an unbounded
`read(-1)`. The 12000-event allocation case failed its compact representation
assertion: tuple events, 4702105 retained bytes and 10381944 peak bytes.

Root review found a separate first-cause location error in the draft syntax pass.
The two added malformed-property regressions both failed before correction:
the first invalid character was position 183; the `0` key was reported as Extra
data at 184 and `1e2` at 186. The strict inspection pass now checks for a quote
before decoding a property token. The tolerant repair pass remains unchanged.

Green command:
`.venv/Scripts/python.exe -m pytest tests/test_integrity_stream.py tests/test_storage.py tests/test_journal_recovery.py -q -o addopts= --tb=short --junitxml=.artifacts/source-loading/repair-green.xml`

Result: 83 passed in 24.94s. This includes 20 new integrity-stream cases, 56 existing
storage cases and 7 existing journal recovery cases. Ruff check, Ruff format check
and Pyright passed for integrity.py, repair_reader.py, recovery_events.py,
recording_journal.py and test_integrity_stream.py. Root performs the combined
final source suite and differential rerun after this handoff.

`repair_allocations.py` and `repair_allocations.json` preserve a causal comparison
on the same preexisting 4453207-byte, 40000-event file with one invalid coordinate.
Both recover 39999 events, with identical header, event checksum and diagnostics,
and preserve the source bytes. One baseline run retained 15565581 bytes and
peaked 37596665 bytes; one current run retained 702708 bytes and peaked 1319009 bytes.
These are traced Python allocations during repair, not total application memory.
Production source hashes and input hash are saved in the JSON output.

The allocation harness's first attempt used nonexistent Header.to_dict after
measurement and failed before saving output. It was corrected to dataclasses.asdict
and rerun. This harness error did not change production source or source input.

Minor static issues caught and corrected before handoff: captured builder lifetime
annotation after release, bounded StringIO.read signature, explicit fake Path.open
signature, and line length. RecoveryEvents is documented as a one-shot accumulator
and both callers finalize it exactly once.
