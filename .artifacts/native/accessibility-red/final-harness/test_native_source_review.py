"""Compile native source excerpts against inert dependencies; no HWNDs or input."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from build_support.native import configuration, toolchain

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / 'src/maus/native/windows'


def _between(source: str, start: str, end: str) -> str:
    return source[source.index(start) : source.index(end, source.index(start))]


def _block(source: str, start: str) -> str:
    """Extract one known statement block, preserving production code exactly."""
    first = source.index(start)
    opening = source.index('{', first)
    depth = 1
    for index in range(opening + 1, len(source)):
        depth += (source[index] == '{') - (source[index] == '}')
        if not depth:
            return source[first : index + 1]
    raise AssertionError('Unterminated source block')


@pytest.fixture(scope='module')
def source_probe(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if sys.platform != 'win32':
        pytest.skip('Requires the existing Windows compiler')
    output = tmp_path_factory.mktemp('native-source-review')
    timeline = (NATIVE / 'timeline.cpp').read_text('utf-8')
    overlay = (NATIVE / 'overlay.cpp').read_text('utf-8')
    dialogs = (NATIVE / 'dialogs.cpp').read_text('utf-8')
    host = (NATIVE / 'host.cpp').read_text('utf-8')
    accessibility = (NATIVE / 'accessibility.cpp').read_text('utf-8')
    snippets = {
        'accessibility_update.inc': _between(
            accessibility,
            '  void update(ViewIdentity identity,',
            '  bool handle_message(',
        ),
        'accessibility_property.inc': _between(
            accessibility,
            '  HRESULT STDMETHODCALLTYPE GetPropertyValue(',
            '  HRESULT STDMETHODCALLTYPE get_HostRawElementProvider(',
        ),
        'accessibility_notify.inc': _between(
            accessibility, '  void notify(bool structure,', '\npublic:\n  Surface('
        ),
        'accessibility_cache.inc': _between(
            accessibility, 'constexpr UINT DRAIN', 'bool same('
        ),
        'accessibility_queries.inc': _between(
            accessibility, 'bool same(', 'HRESULT string_value('
        ),
        'accessibility_drain.inc': _between(
            accessibility,
            '  bool handle_message(',
            '  IRawElementProviderSimple *provider()',
        ),
        'accessibility_close.inc': _between(
            accessibility, '  void close() noexcept override {', '\n};\n} // namespace'
        ),
        'accessibility_describe.inc': _between(
            accessibility, 'HRESULT describe_accessibility(', 'HWND node_focus_surface('
        ),
        'timeline_cache.inc': _between(
            timeline, '  void accessible_event(', '  void refresh_accessibility_bounds('
        ),
        'overlay_cache.inc': _between(
            overlay, '    void accessible_event(', '    void publish_accessibility('
        ),
        'timeline_key.inc': _between(
            timeline, '  void key(UINT key', '  static LRESULT CALLBACK procedure('
        ),
        'dialog_close.inc': _block(dialogs, 'if (message == WM_CLOSE)'),
        'dialog_cancel.inc': _block(
            dialogs, 'if (id == CANCEL || id == DISCARD || id == ACCEPT || id == SAVE)'
        ),
        'host_snapshot.inc': _between(
            host,
            '      std::vector<Host *> snapshot;',
            '      for (auto *item : snapshot)',
        ),
        'host_routing.inc': _between(
            host, '      for (auto *item : snapshot)', '    } catch (...) {'
        ),
        'host_pick_result.inc': _between(
            host, '  case MAUS_UPDATE_PICK_RESULT: {', '  case MAUS_UPDATE_FOCUS: {'
        ),
        'host_viewport.inc': _between(
            host, '  case MAUS_UPDATE_VIEWPORT:', '  case MAUS_UPDATE_EVENTS:'
        ),
        'timeline_constructor.inc': _between(
            timeline, '  NativeTimeline(HWND parent', '  HWND window() const noexcept'
        ),
        'dialog_storage.inc': next(
            line for line in dialogs.splitlines() if 'dialogs_;' in line
        ),
        'dialog_numbers.inc': _between(
            dialogs, 'std::wstring value_number(', '// Ordered text lists'
        ),
        'dialog_list_codec.inc': _between(
            dialogs,
            'std::wstring encode_list(',
            'std::vector<std::wstring> token_list(',
        ),
        'dialog_reply.inc': _between(
            dialogs, '  void reply(Dialog &d', '  void change(Dialog &d'
        ),
        'dialog_retain_token.inc': _between(
            dialogs[dialogs.index('  void show(') :],
            '        if (field.spec.value.kind == MAUS_VALUE_TEXT_TOKEN ||',
            '      }\n      int x =',
        ),
        'dialog_browse.inc': _between(
            dialogs, '  void browse(Dialog &d)', '  static LRESULT CALLBACK procedure('
        ),
        'dialog_manager_close.inc': _between(
            dialogs, '  void close(uint64_t id)', '  bool keyboard(MSG &message)'
        ),
        'dialog_dispatch_lifetime.inc': (
            _between(
                dialogs,
                '    std::shared_ptr<Dialog> dispatch_lifetime;',
                '    try {\n      if (d',
            )
            if '    std::shared_ptr<Dialog> dispatch_lifetime;' in dialogs
            else ''
        ),
        'dialog_dispatch_error.inc': _between(
            dialogs[
                dialogs.index(
                    '    } catch (const Error &error) {',
                    dialogs.index('  static LRESULT CALLBACK procedure'),
                ) :
            ],
            '      if (d',
            '    } catch (...) {',
        ),
        'timeline_validate.inc': _between(
            timeline, '  void validate_batch(', '  void invalidate_transaction('
        ),
        'overlay_validate.inc': _between(
            overlay,
            '    MausResult validate_batch(',
            '    void invalidate_transaction(',
        ),
        'timeline_begin.inc': _between(
            timeline[timeline.index('  void batch(') :],
            '        sequence_ = batch.batch_sequence;',
            '        active_ = true;',
        ),
        'overlay_begin.inc': _between(
            overlay,
            '                transaction_=true; failed_=false;',
            '                receipt_.status=MAUS_RECEIPT_REBUILDING;',
        ),
    }
    for name, code in snippets.items():
        (output / name).write_text(code, encoding='utf-8')
    paths, config = toolchain(ROOT), configuration(ROOT)
    compiler, sdk = paths['compiler'], paths['sdk']
    executable = output / 'source_review_probe.exe'
    includes = [compiler / 'include', NATIVE, output] + [
        sdk / 'Include' / config['sdk'] / part for part in ('ucrt', 'shared', 'um')
    ]
    libraries = [compiler / 'lib/x64'] + [
        sdk / 'Lib' / config['sdk'] / part / 'x64' for part in ('ucrt', 'um')
    ]
    command = [
        str(compiler / 'bin/Hostx64/x64/cl.exe'),
        '/nologo',
        '/std:c++17',
        '/EHsc',
        '/W4',
        '/WX',
        '/MD',
        '/utf-8',
        '/DUNICODE',
        '/D_UNICODE',
        *[f'/I{path}' for path in includes],
        str(ROOT / 'tests/native/source_review_probe.cpp'),
        f'/Fo{output}{os.sep}',
        f'/Fe{executable}',
        '/link',
        *[f'/LIBPATH:{path}' for path in libraries],
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    return executable


@pytest.mark.parametrize(
    'scenario',
    [
        'dialog-close',
        'dialog-cancel',
        'timeline-cache',
        'overlay-cache',
        'busy-tab',
        'host-snapshot',
        'host-snapshot-replacement',
        'host-pick-result',
        'host-viewport',
        'timeline-constructor',
        'dialog-picker',
        'dialog-picker-exception',
        'dialog-numbers',
        'dialog-list-codec',
        'dialog-token-retain',
        'dialog-reply-token-rollback',
        'timeline-duration',
        'timeline-source-count',
        'overlay-duration',
        'overlay-source-count',
        'accessibility-update-text',
        'accessibility-update-items',
        'accessibility-property-failure',
        'accessibility-notify-failure',
        'accessibility-request-lifetime',
        'accessibility-description-failure',
    ],
)
def test_native_source_contract(source_probe: Path, scenario: str) -> None:
    result = subprocess.run(
        [str(source_probe), scenario], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr
