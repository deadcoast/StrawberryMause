"""Build configuration must describe one coherent executable workflow."""

from pathlib import Path

import pytest
import yaml


def test_native_build_is_explicit_and_keeps_compatibility_output_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import build_desktop

    commands: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> None:
        commands.append(command)

    monkeypatch.setattr(
        build_desktop, '__file__', str(tmp_path / 'scripts/build_desktop.py')
    )
    monkeypatch.setattr(build_desktop.subprocess, 'run', run)
    monkeypatch.setattr(build_desktop, 'source_hashes', lambda root: {})
    monkeypatch.setattr(build_desktop, 'build_native', lambda root: root / 'host.dll')
    monkeypatch.setattr(
        build_desktop, 'write_manifest', lambda path, sources, **kwargs: None
    )
    legacy = build_desktop.build()
    native = build_desktop.build(native_windows=True)
    console = build_desktop.build(console=True, native_windows=True)
    assert legacy.parent == tmp_path / 'dist/desktop'
    assert native.parent == console.parent == tmp_path / 'dist/native-desktop'
    assert commands[0][-1].endswith('ui\\app.py') or commands[0][-1].endswith(
        'ui/app.py'
    )
    assert Path(commands[1][-1]) == tmp_path / 'src/maus/ui/windows/app.py'
    for excluded in ('PySide6.QtGui', 'PySide6.QtWidgets', 'maus.application.video_qt'):
        assert ['--exclude-module', excluded] == commands[1][
            commands[1].index(excluded) - 1 : commands[1].index(excluded) + 1
        ]
    assert '--exclude-module' not in commands[2]  # Compatibility CLI video remains.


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
    monkeypatch.setattr(
        build_desktop, 'write_manifest', lambda path, sources, **kwargs: None
    )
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
