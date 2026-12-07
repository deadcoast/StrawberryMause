"""Setuptools hooks compile the same C ABI for wheels and editable installations."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import ClassVar

from setuptools import Command, Distribution
from setuptools.command.bdist_wheel import bdist_wheel
from setuptools.command.build import build

from build_support.native import (
    BUILD_INPUTS,
    NATIVE_DIRECTORY,
    PACKAGE_DIRECTORY,
    build_native,
    configuration,
)

ROOT = Path(__file__).resolve().parents[1]
_PACKAGE = Path('maus/ui/windows/bin/win_amd64')
_ARTIFACTS = ('maus_host.dll', 'build.json')


class NativeDistribution(Distribution):
    def has_ext_modules(self) -> bool:
        # The C ABI library is platform dependent even though it uses no CPython
        # extension ABI. This routes outputs to platlib; NativeWheel sets its tag.
        return sys.platform == 'win32'


class NativeWheel(bdist_wheel):
    def get_tag(self) -> tuple[str, str, str]:
        tag = super().get_tag()
        return ('py3', 'none', 'win_amd64') if sys.platform == 'win32' else tag


class NativeBuild(build):
    sub_commands = [
        *build.sub_commands,
        ('build_native', lambda command: sys.platform == 'win32'),
    ]


class BuildNative(Command):
    description = 'compile the Windows native frontend with the declared toolchain'
    user_options: ClassVar[
        list[tuple[str, str, str]] | list[tuple[str, str | None, str]]
    ] = []
    editable_mode = False

    def initialize_options(self) -> None:
        self.build_lib: str | None = None

    def finalize_options(self) -> None:
        self.set_undefined_options('build', ('build_lib', 'build_lib'))

    def run(self) -> None:
        if sys.platform != 'win32':
            return
        assert self.build_lib is not None
        destination = (
            ROOT / PACKAGE_DIRECTORY
            if self.editable_mode
            else (Path(self.build_lib) / _PACKAGE)
        )
        build_native(ROOT, destination)
        # Compiler diagnostics are retained by explicit developer builds, not
        # included as runtime resources in a wheel.
        if not self.editable_mode:
            (destination / 'build.log').unlink(missing_ok=True)

    def get_outputs(self) -> list[str]:
        assert self.build_lib is not None
        return [str(Path(self.build_lib) / _PACKAGE / name) for name in _ARTIFACTS]

    def get_output_mapping(self) -> dict[str, str]:
        if not self.editable_mode:
            return {}
        return {
            output: str(ROOT / PACKAGE_DIRECTORY / Path(output).name)
            for output in self.get_outputs()
        }

    def get_source_files(self) -> list[str]:
        names = [
            str(NATIVE_DIRECTORY / name) for name in configuration(ROOT)['sources']
        ]
        names += [
            str(path.relative_to(ROOT))
            for path in (ROOT / NATIVE_DIRECTORY).glob('*.h')
        ]
        return sorted(set([*names, *BUILD_INPUTS]))
