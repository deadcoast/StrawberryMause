"""PAC040 inert acceptance/value comparison; no file loading or native execution.

Run from the repository with .venv/Scripts/python.exe. Inputs are reproduced from
the fixed seed and constants below. Both APIs consume the same generated text;
the new reader receives bounded StringIO reads of varying sizes.
"""

from __future__ import annotations

import hashlib
import json
import random
import sys
from io import StringIO
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / 'src'))

from maus.application.session_reader import read_session
from maus.domain.session import MausDataMap

SEED = 40040
MUTATIONS = 14000
CHUNKS = (1, 2, 3, 7, 64, 65536)
HEADER = '{"version":"1.0","created":"test","duration":100,"resolution":[10,20]}'
EVENT = '{"id":"one","time":10,"grid":{"x":0.25,"y":0.75},"action":{"type":"move","button":"left"}}'
DOCUMENT = '{"header":' + HEADER + ',"events":[' + EVENT + ']}'
VALUES = [
    'null', 'true', 'false', '0', '01', '1e', 'NaN', 'Infinity', '-Infinity',
    '[]', '{}', '"x"', '"\\ud800"', '[null]', '["}"]', '[{}]',
    '"\\u0068eader"', '"\\\\\\\""',
]


class BoundedStream(StringIO):
    def __init__(self, text: str, limit: int) -> None:
        super().__init__(text)
        self.limit = limit

    def read(self, size: int = -1) -> str:
        assert 0 < size <= 65536
        return super().read(min(size, self.limit))


def main() -> None:
    rng = random.Random(SEED)
    bases = [
        DOCUMENT,
        '{"events":[' + EVENT + '],"header":' + HEADER + '}',
        '{"header":null,' + DOCUMENT[1:],
        '{"events":[null],' + DOCUMENT[1:],
    ]
    wires = [
        '{' + json.dumps(key) + ':' + value + ',' + DOCUMENT[1:]
        for value in VALUES
        for key in ('header', 'metadata', 'events')
    ]
    for _ in range(MUTATIONS):
        wire = rng.choice(bases)
        start = rng.randrange(len(wire) + 1)
        end = min(len(wire), start + rng.randrange(5))
        addition = rng.choice((
            '', ' ', '\u00a0', ':', ',', '}', ']', '"', '\\', '0', '1e2',
            '\t', rng.choice(VALUES),
        ))
        wires.append(wire[:start] + addition + wire[end:])

    accepted = 0
    input_digest = hashlib.sha256()
    for index, wire in enumerate(wires):
        chunk = rng.choice(CHUNKS)
        input_digest.update(json.dumps([wire, chunk]).encode('ascii') + b'\n')
        original = loaded = None
        try:
            original = MausDataMap.from_json(wire)
        except (ValueError, TypeError, RecursionError):
            pass
        try:
            loaded = read_session(BoundedStream(wire, chunk))
        except (ValueError, TypeError, RecursionError):
            pass
        assert (original is None) == (loaded is None), (index, repr(wire))
        if original is not None:
            assert original == loaded, (index, repr(wire))
            accepted += 1

    source_paths = (
        'src/maus/application/session_reader.py',
        'src/maus/domain/session.py',
        'src/maus/domain/packed.py',
    )
    print(json.dumps({
        'scope': 'Pure generated-text acceptance and decoded-value differential',
        'seed': SEED,
        'generated_documents': len(wires),
        'duplicate_prefix_documents': len(VALUES) * 3,
        'mutated_documents': MUTATIONS,
        'accepted_by_both': accepted,
        'rejected_by_both': len(wires) - accepted,
        'mismatches': 0,
        'chunk_sizes': CHUNKS,
        'wire_and_chunk_sha256': input_digest.hexdigest(),
        'source_sha256': {
            path: hashlib.sha256((REPOSITORY / path).read_bytes()).hexdigest()
            for path in source_paths
        },
        'limits': 'Acceptance and values only; exception text/type equivalence, '
        'filesystem IO, allocations, and native behavior are not tested.',
    }, indent=2))


if __name__ == '__main__':
    main()
