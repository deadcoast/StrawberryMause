"""Register native build commands; project metadata remains in pyproject.toml."""

import sys
from pathlib import Path

from setuptools import setup

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_support.commands import (  # noqa: E402
    BuildNative,
    NativeBuild,
    NativeDistribution,
    NativeWheel,
)

setup(
    distclass=NativeDistribution,
    cmdclass={
        'build': NativeBuild,
        'build_native': BuildNative,
        'bdist_wheel': NativeWheel,
    },
)
