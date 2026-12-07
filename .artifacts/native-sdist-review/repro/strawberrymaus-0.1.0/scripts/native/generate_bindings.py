"""Generate ctypes declarations from the deliberately restricted native C ABI.

This is not a general C parser. Unsupported declarations fail the build instead
of guessing layout. Independently authored ctypes and compiled C/C++ assertions
verify the output; production code never parses the header at runtime.
"""

from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path


def generate(header: Path) -> str:
    raw = header.read_bytes()
    source = re.sub(r'/\*.*?\*/|//[^\n]*', '', raw.decode('utf-8'), flags=re.S)
    lines = [
        '"""Generated from native/windows/abi.h; edit the header and regenerate."""',
        '',
        'import ctypes as c',
        '',
        f'ABI_HEADER_SHA256 = {hashlib.sha256(raw).hexdigest()!r}',
        'MausWakeFn = c.CFUNCTYPE(c.c_int32, c.c_void_p)',
        '',
    ]
    constants: dict[str, int] = {}
    for name, number in re.findall(r'#define (MAUS_\w+) UINT32_C\(([^)]+)\)', source):
        constants[name] = int(number, 0)
    for body in re.findall(r'enum \w+\s*\{([^}]+)\};', source):
        for entry in body.split(','):
            if not entry.strip():
                continue
            match = re.fullmatch(
                r'\s*(MAUS_\w+)\s*=\s*(-?(?:0x[0-9a-fA-F]+|\d+))\s*', entry
            )
            if not match:
                raise ValueError(f'Unsupported ABI enum entry: {entry!r}')
            name, number = match.groups()
            if name in constants:
                raise ValueError(f'Duplicate ABI constant {name}')
            constants[name] = int(number, 0)
    if 'MAUS_ABI_V1' not in constants:
        raise ValueError('Missing ABI version')
    lines += [f'{name} = {value}' for name, value in constants.items()]
    types = {
        'uint32_t': 'c.c_uint32',
        'uint64_t': 'c.c_uint64',
        'int32_t': 'c.c_int32',
        'int64_t': 'c.c_int64',
        'double': 'c.c_double',
        'void*': 'c.c_void_p',
        'MausWakeFn': 'MausWakeFn',
        'MausResult': 'c.c_int32',
    }
    structures = []
    pattern = r'typedef (struct|union) (\w+)\s*\{([^}]+)\}\s*(\w+)\s*;'
    for match in re.finditer(pattern, source):
        kind, name, body, alias = match.groups()
        if name != alias or name in types:
            raise ValueError(f'Unsupported ABI alias/duplicate: {name}/{alias}')
        members = []
        for declaration in body.split(';'):
            if not declaration.strip():
                continue
            field = re.fullmatch(r'\s*(\w+\s*\*?)\s+(.+?)\s*', declaration, re.S)
            if not field:
                raise ValueError(f'Unsupported ABI declaration: {declaration!r}')
            type_name, names = field.groups()
            type_name = re.sub(r'\s+', '', type_name)
            if type_name not in types:
                raise ValueError(f'Unknown ABI field type: {type_name}')
            for member in names.split(','):
                member = member.strip()
                if not re.fullmatch(r'\w+', member):
                    raise ValueError(f'Unsupported ABI member: {member!r}')
                members.append((member, types[type_name]))
        if len({member for member, _ in members}) != len(members):
            raise ValueError(f'Duplicate ABI member in {name}')
        base = 'Union' if kind == 'union' else 'Structure'
        lines += [
            '',
            '',
            f'class {name}(c.{base}):',
            '    _pack_ = 8',
            '    _fields_ = [',
        ]
        lines += [
            f'        ({member!r}, {type_name}),' for member, type_name in members
        ]
        lines += ['    ]']
        types[name] = name
        structures.append(name)
    if not structures:
        raise ValueError('Missing ABI structures')
    lines += ['', '', 'STRUCTURES = (']
    lines += [f'    {name},' for name in structures]
    lines += [')', '']
    return '\n'.join(lines)


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    result = generate(root / 'src/maus/native/windows/abi.h')
    target = root / 'src/maus/ui/windows/abi.py'
    if args.check:
        if not target.is_file() or target.read_text(encoding='utf-8') != result:
            raise SystemExit(
                'Native ctypes bindings are stale; regenerate before building'
            )
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(result, encoding='utf-8', newline='\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
