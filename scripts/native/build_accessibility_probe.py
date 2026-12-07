"""Build/run the hidden owned-HWND UIA provider contract probe, without input."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from build_support.native import configuration, sha256, toolchain  # noqa: E402


def main() -> int:
    config, paths = configuration(ROOT), toolchain(ROOT)
    compiler_root, sdk = paths['compiler'], paths['sdk']
    compiler = compiler_root / 'bin/Hostx64/x64/cl.exe'
    output = ROOT / '.artifacts/native/accessibility'
    output.mkdir(parents=True, exist_ok=True)
    sources = [
        ROOT / 'src/maus/native/windows/accessibility.cpp',
        ROOT / 'tests/native/accessibility_probe.cpp',
    ]
    tracked = sources + [
        Path(__file__),
        ROOT / 'src/maus/native/windows/accessibility.h',
        ROOT / 'src/maus/native/windows/host_api.h',
        ROOT / 'src/maus/native/windows/abi.h',
        ROOT / 'build_support/windows.json',
    ]
    host = ROOT / 'src/maus/ui/windows/bin/win_amd64/maus_host.dll'
    full_host = '--host' in sys.argv[1:]
    if full_host:
        manifest = json.loads(host.with_name('build.json').read_text('utf-8'))
        if any(sha256(ROOT / path) != digest
               for path, digest in manifest['sources'].items()):
            raise ValueError('Full host build is stale; rebuild before UIA proof')
        tracked += [host, host.with_name('build.json')]
        tracked += list((ROOT / 'src/maus/native/windows').glob('*.cpp'))
        tracked += list((ROOT / 'src/maus/native/windows').glob('*.h'))
    hashes = {str(path.relative_to(ROOT)): sha256(path) for path in tracked}
    includes = [compiler_root / 'include'] + [
        sdk / 'Include' / config['sdk'] / part
        for part in ('ucrt', 'shared', 'um', 'winrt')
    ]
    libraries = [compiler_root / 'lib/x64'] + [
        sdk / 'Lib' / config['sdk'] / part / 'x64' for part in ('ucrt', 'um')
    ]
    executable = output / 'accessibility_probe.exe'
    args = [str(compiler), '/nologo', '/std:c++17', '/EHsc', '/W4', '/WX', '/MD']
    args += ['/utf-8', '/DUNICODE', '/D_UNICODE']
    args += [f'/I{path}' for path in includes]
    args += [str(path) for path in sources]
    args += [f'/Fo{output}{os.sep}', f'/Fe{executable}', '/link']
    args += [f'/LIBPATH:{path}' for path in libraries]
    args += [
        'user32.lib', 'ole32.lib', 'oleaut32.lib', 'oleacc.lib',
        'uiautomationcore.lib', 'uuid.lib',
    ]
    env = {
        key: value for key, value in os.environ.items()
        if key.upper() not in {
            'CL', '_CL_', 'LINK', '_LINK_', 'INCLUDE', 'LIB', 'LIBPATH', 'PATH'
        }
    }
    env['PATH'] = os.pathsep.join((
        str(compiler.parent),
        str(Path(os.environ['SystemRoot']) / 'System32')
    ))
    built = subprocess.run(args, env=env, capture_output=True, text=True, timeout=120)
    (output / 'compile.log').write_text(
        built.stdout + built.stderr, encoding='utf-8'
    )
    if built.returncode:
        print(built.stdout + built.stderr)
        return built.returncode
    run = subprocess.run(
        [str(executable), *([str(host)] if full_host else [])],
        capture_output=True, text=True, timeout=20
    )
    stable = all(sha256(path) == hashes[str(path.relative_to(ROOT))]
                 for path in tracked)
    proof = {
        'source_sha256': hashes, 'source_stable': stable,
        'compile_exit_code': built.returncode, 'exit_code': run.returncode,
        'visible_windows': False, 'input_injected': False,
        'actual_host_dll': full_host,
        'output': run.stdout + run.stderr,
    }
    filename = 'proof-host.json' if full_host else 'proof.json'
    serialized = json.dumps(proof, indent=2)
    stamp = datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')
    (output / filename.replace('.json', f'-{stamp}.json')).write_text(
        serialized, encoding='utf-8'
    )
    (output / filename).write_text(serialized, encoding='utf-8')
    print(run.stdout + run.stderr)
    return run.returncode if stable else 2


if __name__ == '__main__':
    raise SystemExit(main())
