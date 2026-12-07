"""Build configuration must describe one coherent executable workflow."""

from pathlib import Path

import pytest
import yaml


@pytest.mark.macos_legacy
def test_macos_build_declares_lazy_native_frameworks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import build_desktop

    commands: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> None:
        commands.append(command)

    monkeypatch.setattr(
        build_desktop, '__file__', str(tmp_path / 'scripts' / 'build_desktop.py')
    )
    monkeypatch.setattr(build_desktop.sys, 'platform', 'darwin')
    monkeypatch.setattr(build_desktop.subprocess, 'run', run)
    monkeypatch.setattr(build_desktop, 'source_hashes', lambda root: {})
    monkeypatch.setattr(build_desktop, 'write_manifest', lambda path, sources: None)
    build_desktop.build()
    build_desktop.build(console=True)
    for command in commands:
        hidden = {
            command[index + 1]
            for index, value in enumerate(command)
            if value == '--hidden-import'
        }
        assert {'Quartz', 'ApplicationServices'} <= hidden


def test_ci_yaml_has_no_silently_overwritten_mapping_keys() -> None:
    tree = yaml.compose(
        (Path(__file__).resolve().parents[1] / '.github/workflows/ci.yml').read_text()
    )

    def check(node: yaml.Node) -> None:
        if isinstance(node, yaml.MappingNode):
            seen: set[str] = set()
            for key, value in node.value:
                assert key.value not in seen, f'Duplicate YAML key: {key.value}'
                seen.add(key.value)
                check(value)
        elif isinstance(node, yaml.SequenceNode):
            for child in node.value:
                check(child)

    assert tree is not None
    check(tree)
