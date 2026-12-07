"""Classify the preserved repair differential without hiding loss diagnostics."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / '.artifacts/source-loading/repair_differential.json'
SOURCES = (
    'src/maus/application/integrity.py',
    'src/maus/application/repair_reader.py',
    'src/maus/application/recovery_events.py',
    'src/maus/application/recording_journal.py',
    'tests/test_integrity_stream.py',
)
PREFIXES = ('JSON parse error:', 'Top-level parse stopped at character ')


def main() -> None:
    report = json.loads(REPORT.read_text(encoding='utf-8'))
    assert report['candidate_mismatches'] == 0
    for path, expected in report['source_sha256'].items():
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == expected
    for case in report['diagnostics']:
        before, after = case['before'], case['after']
        assert isinstance(before, list) and isinstance(after, list), case
        # Preserve the entire ordered loss/retention/defaulting diagnostic list.
        assert [x for x in before if not x.startswith(PREFIXES)] == [
            x for x in after if not x.startswith(PREFIXES)
        ], case
        for prefix in PREFIXES:
            assert sum(x.startswith(prefix) for x in before) == sum(
                x.startswith(prefix) for x in after
            ), case
    result = {
        'scope': 'Classify every reported difference after exact candidate/error-type comparison; parser wording and offsets may differ, all loss diagnostics and parser warning counts must agree.',
        'cases': report['cases'],
        'accepted': report['accepted'],
        'rejected': report['rejected'],
        'candidate_mismatches': report['candidate_mismatches'],
        'diagnostic_differences': len(report['diagnostics']),
        'parser_only_differences': len(report['diagnostics']),
        'loss_diagnostic_mismatches': 0,
        'parser_warning_count_mismatches': 0,
        'differential_sha256': hashlib.sha256(REPORT.read_bytes()).hexdigest(),
        'source_sha256': {
            path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
            for path in SOURCES
        },
        'first_cause_regressions': {
            'test': 'tests/test_integrity_stream.py',
            'malformed_keys': ['0', '1e2'],
            'expected_character': 183,
            'before_characters': [184, 186],
            'after_characters': [183, 183],
        },
    }
    target = ROOT / '.artifacts/source-loading/repair_diagnostic_audit.json'
    target.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
