"""Exercise delegated clipboard ownership without touching the desktop clipboard."""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from prompt_enhancer import clipboard as cb


@pytest.fixture
def source(monkeypatch):
    clipboard = cb.TransactionalClipboard()
    monkeypatch.setattr(clipboard, "_open_clipboard", nullcontext)
    monkeypatch.setattr(clipboard, "get_sequence_number", Mock(return_value=10))
    monkeypatch.setattr(cb.win32clipboard, "GetClipboardOwner", Mock(return_value=99))
    monkeypatch.setattr(cb.win32process, "GetWindowThreadProcessId", Mock(return_value=(1, 22)))
    monkeypatch.setattr(cb.win32clipboard, "IsClipboardFormatAvailable", lambda _: True)
    monkeypatch.setattr(cb.win32clipboard, "GetClipboardData", Mock(return_value="draft"))
    handles = {11: Mock(), 22: Mock()}
    monkeypatch.setattr(cb.win32api, "OpenProcess", Mock(side_effect=lambda _, __, pid: handles[pid]))
    monkeypatch.setattr(cb, "_process_family", Mock(return_value=cb._WHATSAPP_FAMILY))
    monkeypatch.setattr(cb.win32process, "GetProcessTimes",
                        Mock(side_effect=[{"CreationTime": 1}, {"CreationTime": 2}]))
    entries = iter([(11, 1, "WhatsApp.Root.exe"), (22, 11, "msedgewebview2.exe")])

    def populate(snapshot, ptr):
        row = next(entries, None)
        if not row:
            return False
        ptr._obj.pid, ptr._obj.parent, ptr._obj.image = row
        return True

    monkeypatch.setattr(cb._kernel32, "CreateToolhelp32Snapshot", lambda *_: 123)
    monkeypatch.setattr(cb._kernel32, "Process32FirstW", populate)
    monkeypatch.setattr(cb._kernel32, "Process32NextW", populate)
    monkeypatch.setattr(cb.win32api, "CloseHandle", Mock())
    return clipboard, handles


def test_matching_direct_child(source):
    clipboard, handles = source
    assert clipboard.read_unicode_text(expected_sequence=10, owner_pid=11) == "draft"
    for handle in handles.values():
        handle.Close.assert_called_once()
    cb.win32api.CloseHandle.assert_called_once_with(123)


def test_normal_copy_avoids_snapshot(source):
    clipboard, _ = source
    assert clipboard.read_unicode_text(expected_sequence=10, owner_pid=22) == "draft"
    cb.win32api.OpenProcess.assert_not_called()


@pytest.mark.parametrize("failure", [
    "host", "child", "access", "reused", "snapshot", "sequence", "owner", "pid", "unknown",
    "wrong_parent", "wrong_image", "wrong_host",
])
def test_reject_before_read(source, failure, monkeypatch):
    clipboard, _ = source
    if failure == "host":
        cb._process_family.return_value = None
    elif failure == "child":
        cb._process_family.side_effect = [cb._WHATSAPP_FAMILY, "unrelated"]
    elif failure == "access":
        cb.win32api.OpenProcess.side_effect = PermissionError()
    elif failure == "reused":
        cb.win32process.GetProcessTimes.side_effect = [{"CreationTime": 3}, {"CreationTime": 2}]
    elif failure == "snapshot":
        monkeypatch.setattr(cb._kernel32, "CreateToolhelp32Snapshot", lambda *_: None)
    elif failure == "sequence":
        clipboard.get_sequence_number.side_effect = [10, 11]
    elif failure == "owner":
        cb.win32clipboard.GetClipboardOwner.side_effect = [99, 100]
    elif failure == "pid":
        cb.win32process.GetWindowThreadProcessId.side_effect = [(1, 22), (1, 33)]
    elif failure == "unknown":
        cb.win32clipboard.GetClipboardOwner.return_value = None
    else:
        name = "Process32FirstW" if failure == "wrong_host" else "Process32NextW"
        populate = getattr(cb._kernel32, name)

        def invalid(snapshot, ptr):
            if not populate(snapshot, ptr):
                return False
            if failure == "wrong_parent":
                ptr._obj.parent = 33
            else:
                ptr._obj.image = "unrelated.exe"
            return True

        monkeypatch.setattr(cb._kernel32, name, invalid)
    with pytest.raises(cb.ClipboardChangedError):
        clipboard.read_unicode_text(expected_sequence=10, owner_pid=11)
    cb.win32clipboard.GetClipboardData.assert_not_called()
