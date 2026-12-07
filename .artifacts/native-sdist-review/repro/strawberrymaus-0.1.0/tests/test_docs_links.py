"""Local documentation must navigate correctly on case-sensitive platforms."""

from pathlib import Path

from scripts.check_docs import check_links


def test_missing_target_and_wrong_case_are_reported(tmp_path: Path) -> None:
    docs = tmp_path / 'Docs'
    docs.mkdir()
    (docs / 'Guide.md').write_text('# Guide\n', encoding='utf-8')
    (tmp_path / 'README.md').write_text(
        '[guide](docs/guide.md)\n[missing](absent.md)\n', encoding='utf-8'
    )
    issues = check_links(tmp_path)
    assert any('case' in issue.reason for issue in issues)
    assert any('missing' in issue.reason for issue in issues)


def test_fragment_validation_ignores_fenced_examples(tmp_path: Path) -> None:
    (tmp_path / 'README.md').write_text(
        '# Overview\n[yes](#overview)\n[no](#absent)\n'
        '```md\n[example](not-a-file.md)\n```\n',
        encoding='utf-8',
    )
    issues = check_links(tmp_path)
    assert len(issues) == 1
    assert issues[0].target == '#absent'


def test_reference_links_and_duplicate_heading_anchors(tmp_path: Path) -> None:
    (tmp_path / 'README.md').write_text(
        '# Title\n## Same\n## Same\n[reference][one]\n'
        '[one]: #same-1\n[remote](https://example.test/missing)\n',
        encoding='utf-8',
    )
    assert check_links(tmp_path) == ()


def test_mauson_prose_definition_is_not_a_reference_link(tmp_path: Path) -> None:
    (tmp_path / 'README.md').write_text(
        '[prohib]: Prohibited use of this action, function, format, place or thing.\n',
        encoding='utf-8',
    )
    assert check_links(tmp_path) == ()
