"""Synthetic reports and stub processes only. Never launch the installed kit."""
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import ci_wack as wack


@pytest.mark.parametrize("xml,code,expected", [
    ('<REPORT OVERALL_RESULT="PASS"><TEST RESULT="PASS"/></REPORT>', 0, True),
    ('<REPORT OVERALL_RESULT="PASS"><TEST RESULT="PASS"/></REPORT>', 1, False),
    ('<REPORT OVERALL_RESULT="FAIL"><TEST RESULT="PASS"/></REPORT>', 0, False),
    ('<REPORT OVERALL_RESULT="WARNING"><TEST RESULT="PASS"/></REPORT>', 0, False),
    ('<REPORT OVERALL_RESULT="PASS"><TEST RESULT="PASS"/><TEST RESULT="FAIL"/></REPORT>', 0, False),
    ('<REPORT OVERALL_RESULT="PASS"><TEST RESULT="SKIPPED"/></REPORT>', 0, False),
    ('<REPORT OVERALL_RESULT="PASS"><TEST RESULT="PASS"/><TEST/></REPORT>', 0, False),
    ('<REPORT OVERALL_RESULT="PASS"/>', 0, False),
    ('<REPORT OVERALL_RESULT="PASS">', 0, False),
    ('<!DOCTYPE REPORT><REPORT OVERALL_RESULT="PASS"><TEST RESULT="PASS"/></REPORT>', 0, False),
    ('<REPORT xmlns="urn:test" OVERALL_RESULT="PASS"><TEST><RESULT><![CDATA[PASS]]></RESULT></TEST></REPORT>', 0, True),
])
def test_report_gate(tmp_path, xml, code, expected):
    path = tmp_path / "report.xml"
    path.write_text(xml, encoding="utf-16")
    assert wack.summarize(path, code)[0] is expected


def test_only_safe_fields_leave_runner(tmp_path):
    report = tmp_path / "private.xml"
    report.write_text(r'''<REPORT OVERALL_RESULT="FAIL" USER="private@example.invalid">
        <TEST NAME="private manifest C:\Users\private" RESULT="FAIL">private message</TEST>
        <TEST NAME="::warning::private" RESULT="private"/>
    </REPORT>''')
    passed, lines = wack.summarize(report, 1)
    assert not passed
    assert lines == ["overall FAIL", "test counts FAIL 1, UNKNOWN 1",
                     "test 1 (manifest) FAIL", "test 2 (other) UNKNOWN"]


@pytest.mark.parametrize("case", ["pass", "reset", "timeout", "missing", "error"])
def test_run_and_cleanup(tmp_path, monkeypatch, case):
    tool = tmp_path / "appcert.exe"
    tool.touch()
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv[1])
        assert kwargs["cwd"] == tmp_path
        assert kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        if argv[1] == "reset":
            return subprocess.CompletedProcess(argv, int(case == "reset"))
        assert argv[1:4] == ["test", "-packagefullname", "fixture"]
        assert argv[4] == "-reportoutputpath"
        if case == "timeout":
            raise subprocess.TimeoutExpired("private", 900)
        if case == "error":
            raise OSError("private")
        if case != "missing":
            Path(argv[5]).write_text('<REPORT OVERALL_RESULT="PASS"><TEST RESULT="PASS"/></REPORT>')
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(wack.subprocess, "run", fake_run)
    passed, lines = wack.check(tool, "fixture", tmp_path)
    assert passed == (case == "pass")
    assert "private" not in str(lines)
    assert calls == (["reset"] if case == "reset" else ["reset", "test"])
    assert list(tmp_path.iterdir()) == [tool]


def test_missing_kit_and_local_execution_rejected(tmp_path, monkeypatch):
    assert wack.check(tmp_path / "appcert.exe", "fixture", tmp_path) == (False, ["tool unavailable"])
    monkeypatch.delenv("PHASE8H_RUNNER", raising=False)
    monkeypatch.setattr(sys, "argv", ["ci_wack.py", "Local.WindowsPromptEnhancer_1.0.0.0_x64__0123456789abc"])
    with pytest.raises(SystemExit):
        wack.main()
