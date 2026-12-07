"""PyInstaller diagnostic hook: verify the real packaged DLL without opening UI."""

import json
import sys
from pathlib import Path

if len(sys.argv) == 3 and sys.argv[1] == '--native-library-check':
    from maus.ui.windows.loader import load_native, verify_artifact

    library = load_native()
    directory = Path(str(library._name)).resolve().parent
    data = verify_artifact(directory)
    Path(sys.argv[2]).write_text(
        json.dumps(
            {
                'dll_path': str(directory / 'maus_host.dll'),
                'dll_sha256': data['dll_sha256'],
                'source_fingerprint': data['source_fingerprint'],
                'abi_version': data['abi_version'],
                'native_windows_created': False,
            }
        ),
        encoding='utf-8',
    )
    raise SystemExit(0)
