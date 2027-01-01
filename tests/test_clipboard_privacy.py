"""Selection and privacy checks without live network access."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from prompt_enhancer.app import PromptEnhancerApp
from prompt_enhancer.clipboard import ClipboardLockError, _ambiguous_editor_copy
from prompt_enhancer.window_inspector import EditSelection
from tests.test_phase1_phase2 import _make_pipeline


def test_manual_copy_requests_history_and_cloud_exclusion():
    app = SimpleNamespace(clipboard=Mock())
    PromptEnhancerApp._copy_fallback_text(app, "result")
    app.clipboard.write_text.assert_called_once_with("result", exclude_from_history=True)


def test_editor_guard_applies_to_initial_capture_and_verification():
    pipeline, _, cb, wi, engine, _, _ = _make_pipeline()
    wi.copy_responses = ["draft", "draft"]
    wi.last_input_tick = 0
    read = cb.read_unicode_text
    checks = []

    def editor_read(**kwargs):
        checks.append(kwargs["check_editor"])
        return read(**kwargs) if len(checks) == 1 else None

    cb.read_unicode_text = editor_read
    assert pipeline.refine_selection("general").fallback_shown
    assert checks == [True, True] and not wi.paste_count
    assert cb.current_text == "User existing clipboard"
    wi.copy_responses = ["unselected line"]
    assert pipeline.refine_selection("general").status == "capture_failed"
    assert len(engine.calls) == 1 and cb.current_text == "User existing clipboard"


@pytest.mark.parametrize("metadata, text, blocked", [
    (None, "line\r\n", True),
    (None, "selected", False),
    ('{"isFromEmptySelection":true}', "line", True),
    ('{"isFromEmptySelection":false}', "line\n", False),
    ('vscode-editor-data{"isFromEmptySelection":null}', "line", True),
])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le"])
def test_line_copy_metadata(metadata, text, blocked, encoding):
    assert _ambiguous_editor_copy(text, metadata and metadata.encode(encoding)) is blocked


@pytest.mark.parametrize("field", [EditSelection(2, 2, 2, 12), EditSelection(2, -1, -1, -1)])
def test_native_empty_or_protected_field_never_copied(field):
    pipeline, _, cb, wi, engine, _, _ = _make_pipeline()
    wi.edit_selection = lambda target, **kw: field
    wi.copy_responses = ["unintended"]
    assert pipeline.refine_selection("general").status == "capture_failed"
    assert not wi.copy_count and not engine.calls and cb.seq == 100


@pytest.mark.parametrize("changed", [True, False])
def test_native_content_rechecked_even_without_keyboard_input(changed):
    pipeline, _, cb, wi, engine, _, _ = _make_pipeline()
    wi.edit_selection = lambda target, **kw: EditSelection(2, 0, 5, 5)
    wi.copy_responses = ["draft", "other" if changed else "draft"]
    handler = engine.handler
    seen = []

    def check_clipboard(draft, mode):
        seen.append(cb.current_text)
        return handler(draft, mode)

    engine.handler = check_clipboard
    result = pipeline.refine_selection("general")
    assert seen == [None] and wi.copy_count == 2
    assert result.fallback_shown == changed
    assert wi.paste_count == int(not changed)
    assert cb.current_text == "User existing clipboard"


@pytest.mark.parametrize("external", [True, False])
def test_pre_request_clear_failure_preserves_newer_copy_or_restores_original(external):
    pipeline, _, cb, wi, engine, _, _ = _make_pipeline()
    wi.copy_responses = ["draft"]
    clear = cb.clear_for_capture

    def guarded_clear(**kwargs):
        if wi.copy_count:
            if not external:
                raise ClipboardLockError("busy")
            cb.simulate_external_copy("new copy")
        return clear(**kwargs)

    cb.clear_for_capture = guarded_clear
    assert pipeline.refine_selection("general").status == "capture_failed"
    assert not engine.calls and not wi.paste_count
    assert cb.current_text == ("new copy" if external else "User existing clipboard")
