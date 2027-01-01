"""Synthetic reports and stub processes only. Never launch the installed kit."""
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import ci_wack as wack


@pytest.mark.parametrize("target,expected", [
    ('"sc"', "sc (bare)"), ("'FTP.EXE'", "ftp.exe"),
    ('"private.exe"', "unmapped blocked target"), ('"net.secret"', "unmapped blocked target"),
])
def test_blocked_target_requires_specific_context_and_known_name(target, expected):
    message = wack.ET.Element("MESSAGE")
    message.text = f"File at private/shell.pyd contains a blocked executable reference to {target}."
    assert wack.launch_evidence(message) == f"shell.pyd / {expected}"


def test_blocked_references_are_counted_per_message_and_sanitized(tmp_path):
    path = tmp_path / "report.xml"
    path.write_text('<REPORT OVERALL_RESULT="WARNING"><TEST NAME="Blocked executables" RESULT="FAIL">'
                    '<MESSAGE>private/path/PromptChord.exe CreateProcessW</MESSAGE>'
                    '<MESSAGE TEXT="private/path/tcl86t.dll cmd.exe"/>'
                    '<MESSAGE>tcl86t.dll "cmd"</MESSAGE>'
                    '<MESSAGE>private.pyd unknown.exe</MESSAGE></TEST></REPORT>')
    passed, lines = wack.summarize(path, 0)
    assert not passed and "private" not in str(lines)
    assert "PromptChord.exe / CreateProcessW x1" in lines[-1]
    assert "tcl86t.dll / cmd.exe x1" in lines[-1]
    assert "tcl86t.dll / cmd (bare) x1" in lines[-1]
    assert "unknown / unknown x1" in lines[-1]


def test_cmd_candidates_survive_summary_without_paths_or_false_suffixes(tmp_path):
    path = tmp_path / "report.xml"
    messages = "".join(f'<MESSAGE>private/{name} "CMD"</MESSAGE>' for name in wack.CMD_CANDIDATES)
    path.write_text('<REPORT OVERALL_RESULT="WARNING"><TEST NAME="Blocked executables" RESULT="FAIL">'
                    + messages + '<MESSAGE>private/other.dll CCmdUI cmdlet</MESSAGE></TEST></REPORT>')
    passed, lines = wack.summarize(path, 0)
    assert not passed and "private" not in str(lines)
    assert lines[-1].count(" / cmd (bare) x1") == 23
    assert "cmd.exe" not in lines[-1] and "unknown / unknown x1" in lines[-1]


@pytest.mark.parametrize("message", ["File private could not be processed",
                                     "Could not process the binary private"])
def test_dpi_processing_warning_is_not_lost(tmp_path, message):
    path = tmp_path / "report.xml"
    path.write_text('<REPORT OVERALL_RESULT="WARNING"><TEST NAME="DPIAwarenessValidation" '
                    f'RESULT="WARNING"><MESSAGE>{message}</MESSAGE>'
                    '<MESSAGE>App is not DPI aware</MESSAGE></TEST></REPORT>')
    passed, lines = wack.summarize(path, 0)
    assert not passed and "private" not in str(lines)
    assert lines[-1].endswith("DPI message 1: binary processing failed | DPI message 2: unaware")


@pytest.mark.parametrize("case", ["valid", "mt_error", "missing", "wrong_dpi", "timeout"])
def test_check_installed_resource_separately_from_external_activation(tmp_path, monkeypatch, case):
    installed = tmp_path / "private" / "PromptChord.exe"

    def fake_mt(tool, *args, timeout):
        assert tool == tmp_path / "mt.exe"
        assert f"-inputresource:{installed};#1" in args and "-validate_manifest" in args
        if case == "timeout":
            raise subprocess.TimeoutExpired("private", timeout)
        if case != "missing":
            data = Path("scripts/PromptChord.exe.manifest").read_bytes()
            if case == "wrong_dpi":
                data = data.replace(b"PerMonitorV2", b"PerMonitor")
            Path(args[-1].removeprefix("-out:")).write_bytes(data)
        return int(case == "mt_error")

    monkeypatch.setattr(wack, "invoke", fake_mt)
    monkeypatch.setattr(wack, "activation_context", lambda path:
                        "CreateActCtxW error 5" if path == installed else "PerMonitorV2")
    valid, lines = wack.dpi_evidence(installed, tmp_path, tmp_path)
    assert valid == (case == "valid")
    assert lines[0].endswith("(build) PerMonitorV2")
    assert lines[1].endswith("(installed) CreateActCtxW error 5")
    assert "private" not in str(lines)
    assert not list(tmp_path.iterdir())


def test_dpi_messages_keep_reason_separate_from_heading(tmp_path):
    report = tmp_path / "report.xml"
    report.write_text(r'''<REPORT xmlns="urn:wack" OVERALL_RESULT="WARNING">
      <TEST NAME="DPIAwarenessValidation" RESULT="WARNING">
        <MESSAGE TEXT="The DPI-awareness validation test detected following warnings:"/>
        <MESSAGE><TEXT>File C:\Users\private\PromptChord.exe neither has
          PerMonitorV2 manifested in the manifest nor calls into DPI Awareness APIs
          for ex: user32!SetProcessDpiAwarenessContext</TEXT>
          <DETAIL secret="token">::warning::private</DETAIL></MESSAGE>
      </TEST></REPORT>''')
    passed, lines = wack.summarize(report, 0)
    assert not passed
    assert lines[2].endswith(
        "DPI message 1: validation heading | DPI message 2: PromptChord.exe, "
        "manifest reference, PerMonitorV2 reference, API reference, "
        "SetProcessDpiAwarenessContext, WACK detected neither PMv2 manifest nor DPI API call")
    assert all(value not in lines[2] for value in ("private", "token", "Users", "::"))


def test_dpi_clues_are_bounded_and_never_infer_missing_support(tmp_path):
    report = tmp_path / "report.xml"
    report.write_text('<REPORT OVERALL_RESULT="WARNING">'
                      '<TEST NAME="DPI awareness validation" RESULT="WARNING">'
                      '<MESSAGE>Could not parse manifest</MESSAGE>'
                      '<MESSAGE TEXT="PerMonitor SetProcessDpiAwareness"/>'
                      '<MESSAGE>Per-Monitor V2</MESSAGE>' +
                      '<MESSAGE>private</MESSAGE>' * 4 +
                      '</TEST><TEST NAME="Blocked executables" RESULT="FAIL">'
                      '<MESSAGE>PerMonitorV2</MESSAGE></TEST></REPORT>')
    passed, lines = wack.summarize(report, 0)
    assert not passed
    assert "DPI message 1: manifest reference, inspection error" in lines[2]
    assert "DPI message 2: PerMonitor reference, SetProcessDpiAwareness" in lines[2]
    assert "DPI message 3: PerMonitorV2 reference" in lines[2]
    assert "DPI message 6: unrecognized wording | additional DPI messages omitted" in lines[2]
    assert "DPI message 7" not in lines[2]
    assert "neither" not in lines[2] and "private" not in lines[2]
    assert "DPI message" not in lines[3]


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
                     "test 1 FAIL | unrecognized test | requirement status unknown | messages 0",
                     "test 2 UNKNOWN | unrecognized test | requirement status unknown | messages 0"]


def test_desktop_report_findings_are_identified_by_metadata(tmp_path):
    path = tmp_path / "fixture.xml"
    passes = '<TEST RESULT="PASS"/>' * 21
    path.write_text(f'''<REPORT xmlns="urn:wack" OVERALL_RESULT="WARNING">
      <REQUIREMENTS><REQUIREMENT NUMBER="12" TITLE="Package sanity test">
        {passes}
        <TEST INDEX="88" NAME="Blocked executables" OPTIONAL="TRUE">
          <MESSAGES>
            <MESSAGE TEXT="private/PromptChord.exe references CreateProcessW"/>
            <MESSAGE TEXT="private.pyd contains a blocked executable reference to cmd.exe"/>
          </MESSAGES>
          <RESULT><![CDATA[FAIL]]></RESULT>
        </TEST>
        <TEST RESULT="PASS"/>
      </REQUIREMENT>
      <REQUIREMENT NUMBER="13" TITLE="High-DPI support">
        <TEST INDEX="92" NAME="DPIAwarenessValidation" OPTIONAL="FALSE">
          <MESSAGES><MESSAGE HRESULT="0x80070005"><![CDATA[private DPI-aware]]></MESSAGE></MESSAGES>
          <RESULT><![CDATA[WARNING]]></RESULT>
        </TEST>
      </REQUIREMENT></REQUIREMENTS></REPORT>''', encoding="utf-16")
    passed, lines = wack.summarize(path, 0)
    assert not passed
    assert lines[1] == "test counts FAIL 1, PASS 22, WARNING 1"
    assert lines[2].startswith("test 22 FAIL | Blocked executables | WACK INDEX 88 | Package sanity test")
    assert "optional | messages 2" in lines[2]
    assert "CreateProcessW" in lines[2] and "command interpreter mentioned" in lines[2]
    assert lines[3].startswith("test 24 WARNING | DPI awareness validation | WACK INDEX 92")
    assert "High-DPI support | requirement 13 | required | messages 1" in lines[3]
    assert "0x80070005" in lines[3]
    assert "private" not in str(lines)


def test_index_does_not_imply_name_or_requirement(tmp_path):
    path = tmp_path / "fixture.xml"
    path.write_text('''<REPORT OVERALL_RESULT="PASS">
      <REQUIREMENT TITLE="::warning::private" NUMBER="123456">
        <TEST INDEX="88" RESULT="FAIL" OPTIONAL="private">
          <TEST_NAME>private user</TEST_NAME>
          <MESSAGE TEXT="private 0x80070005" ERRORCODE="0xBAD00000private"/>
        </TEST>
        <TEST INDEX="private" RESULT="WARNING" NAME="Branding"/>
      </REQUIREMENT></REPORT>''')
    passed, lines = wack.summarize(path, 0)
    assert not passed
    assert lines[2] == "test 1 FAIL | unrecognized test | WACK INDEX 88 | requirement status unknown | messages 1"
    assert lines[3] == "test 2 WARNING | Branding | requirement status unknown | messages 0"
    assert "private" not in str(lines)


def test_diagnostic_limits_and_direct_child_fields(tmp_path):
    path = tmp_path / "fixture.xml"
    test = """<TEST RESULT="FAIL"><TEST_ID>123</TEST_ID><TEST_NAME>Debug configuration</TEST_NAME>
              <OPTIONAL>1</OPTIONAL><MESSAGES>""" + "".join(
        f'<MESSAGE ERROR_CODE="0x8007000{i}"/>' for i in range(6)) + "</MESSAGES></TEST>"
    path.write_text('<REPORT OVERALL_RESULT="FAIL">' + test * 31 + '</REPORT>')
    passed, lines = wack.summarize(path, 0)
    assert not passed and len(lines) == 32
    assert lines[1] == "test counts FAIL 31"
    assert "Debug configuration | WACK TEST_ID 123 | optional | messages 6" in lines[2]
    assert lines[2].count("0x") == 3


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
