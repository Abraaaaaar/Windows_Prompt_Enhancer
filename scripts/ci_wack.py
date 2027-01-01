"""Run the installed-package WACK suite on disposable Windows CI only."""
import ctypes
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path


class ReportTree(ET.TreeBuilder):
    def doctype(self, *args):
        raise ValueError("Unexpected document type")


def local_name(name):
    return name.rsplit("}", 1)[-1].upper()


def field(node, key):
    for name, value in node.attrib.items():
        if local_name(name) == key:
            return value.strip().upper()
    for child in node:
        if child.tag.split("}")[-1].upper() == key:
            return (child.text or "").strip().upper()
    return ""


def normalized(value):
    return re.sub("[^a-z0-9]", "", value.lower())


# These are labels, not a positional map. Different kits can reorder or omit tests.
TEST_LABELS = {normalized(label): label for label in (
    "Install signed driver and executable files", "User account control run level",
    "Application count", "App manifest", "File association verbs", "Registry checks",
    "Enterprise features", "Resource packages", "Banned file analyzer",
    "Private code signing", "App resources", "Branding", "Debug configuration",
    "Special use capabilities", "ExclusiveTo attribute", "Type location",
    "Type name case-sensitivity", "Type name correctness", "General metadata correctness",
    "Properties", "Archive files usage", "Blocked executables", "Platform appropriate files",
    "DPI awareness validation", "Supported API", "Binary analyzer", "Crashes and hangs",
    "App launch", "App suspend", "App manifest resources", "Package compliance",
)}
GROUPS = {normalized(label): label for label in (
    "Digitally signed file test", "User account control (UAC) test", "Package compliance test",
    "Windows security features test", "App manifest resources tests", "Debug configuration test",
    "App Capabilities test", "Windows Runtime metadata validation", "Package sanity test",
    "High-DPI support", "Supported API test", "Performance test", "Platform appropriate files test",
)}

# Message text stays private. Render only matching constants, never captured substrings.
HINTS = {
    "launch API reference": ("launch process", "process launch", "createprocess", "shellexecute", "winexec"),
    "blocked executable reference": ("blocked executable", "blocked process"),
    "DPI awareness": ("dpi-aware", "dpi aware", "dpiaware", "high dpi", "high-dpi"),
    "debug build": ("debug configuration", "debug version", "debug build"),
    "unsupported API": ("unsupported api", "not supported for this application type"),
    "signature issue": ("not signed", "invalid signature", "unsigned file"),
    "architecture mismatch": ("wrong architecture", "architecture mismatch"),
    "access denied": ("access denied", "access is denied"),
    "timeout": ("timed out", "timeout"),
    "PromptChord executable mentioned": ("promptchord.exe",),
    "bundled Python component mentioned": ("python313.dll", ".pyd"),
    "CreateProcessW": ("createprocessw",),
    "ShellExecuteW": ("shellexecutew",),
    "command interpreter mentioned": ("cmd.exe", "powershell.exe"),
}


DPI_CLUES = {
    "PromptChord.exe": r"\bpromptchord\.exe\b",
    "validation heading": r"validation test detected",
    "manifest reference": r"\bmanifest(?:ed)?\b",
    "PerMonitorV2 reference": r"\bper[- ]?monitor[- ]?v(?:ersion *)?2\b",
    "PerMonitor reference": r"\bper[- ]?monitor\b(?![- ]?v(?:ersion *)?2\b)",
    "system aware": r"\bsystem[- ]?aware\b",
    "unaware": r"\b(?:not (?:high[- ])?dpi[- ]?aware|dpi[- ]?unaware)\b",
    "API reference": r"\bdpi[- ]?awareness apis?\b",
    "SetProcessDpiAwarenessContext": r"\bsetprocessdpiawarenesscontext\b",
    "SetProcessDpiAwareness": r"\bsetprocessdpiawareness\b",
    "SetProcessDPIAware": r"\bsetprocessdpiaware\b",
    "inspection error": r"\b(?:unable to|failed to|could not) (?:read|parse|open|inspect|load)\b",
    "binary processing failed": (
        r"\b(?:(?:could not|cannot|can't|unable to|failed to) (?:be processed|process)"
        r"|processing (?:failed|error)|error processing|was not processed)\b"
    ),
    "WACK detected neither PMv2 manifest nor DPI API call":
        r"\bneither has per[- ]?monitor[- ]?v2 manifested in the manifest nor calls into dpi[- ]?awareness apis?\b",
}


def dpi_message(node, number):
    # Keep evidence per message. An API named as an example does not prove usage.
    parts = [*node.itertext(), *(value for child in node.iter()
                                for value in child.attrib.values())]
    text = " ".join(" ".join(parts).lower().split())
    clues = [label for label, pattern in DPI_CLUES.items() if re.search(pattern, text)]
    return f"DPI message {number}: " + (", ".join(clues) or "unrecognized wording")


CMD_CANDIDATES = (
    "auto.tcl", "history.tcl", "init.tcl", "package.tcl", "safe.tcl", "tm.tcl",
    "button.tcl", "comdlg.tcl", "console.tcl", "obsolete.tcl", "scrlbar.tcl",
    "tearoff.tcl", "tk.tcl", "scrollbar.tcl", "unsupported.tcl",
    "msgcat-1.6.1.tm", "tcltest-2.5.8.tm", "_socket.pyd", "base_library.zip",
    "_rust.pyd", "libcrypto-3.dll", "libssl-3.dll", "tk86t.dll",
)


def launch_evidence(message):
    """Associate known components and references only within a single TEST88 message."""
    text = " ".join([*message.itertext(), *(v for n in message.iter() for v in n.attrib.values())]).lower()
    components = ("PromptChord.exe", "python313.dll", "tcl86t.dll", "ucrtbase.dll",
                  "win32api.pyd", "win32process.pyd", "shell.pyd", *CMD_CANDIDATES)
    references = ("CreateProcessW", "CreateProcessAsUserW", "ShellExecuteW", "ShellExecuteExW",
                  "WinExec", "_wsystem", "_wspawnv", "_wspawnve", "cmd.exe", "powershell.exe",
                  "reg.exe", "wscript.exe", "cscript.exe", "rundll32.exe", "mshta.exe",
                  "regsvr32.exe", "msiexec.exe", "taskkill.exe")
    # Keep the spelling WACK reported. A bare token is not a filename.
    def mentioned(label):
        pattern = re.escape(label.lower())
        return re.search(r"(?<![\w.])" + pattern + r"(?!\w)", text)

    def labels(options):
        return "+".join(label for label in options if mentioned(label)) or "unknown"

    refs = [label for label in references if mentioned(label)]
    refs.extend(label[:-4] + " (bare)" for label in references if label.endswith(".exe")
                and re.search(r"(?<![\w.])" + re.escape(label[:-4]) + r"(?!\w|\.exe\b)", text))
    if not refs:
        # Match only the reported target, never ordinary prose like "at" or "control".
        targets = ("alg arp at cmd control convert curl dwm edit expand fc find ftp ism locator "
                   "mmc mrt net osk psr reg sc sfc tar timeout vds verifier wpr charmap choice "
                   "compact help label print recover replace setx shutdown sort where winver wsl "
                   "explorer iexplore bash sh python pythonw java msbuild netsh wmic runas "
                   "schtasks pwsh javascript vbscript").split()
        match = re.search(r"""blocked executable reference to\s+["'‘“]?([a-z0-9_-]+)(\.exe)?(?=["'’”\s]|[.]?$)""", text)
        if match and match[1] in targets:
            refs.append(match[1] + (".exe" if match[2] else " (bare)"))
        elif "blocked executable" in text:
            refs.append("unmapped blocked target")
        elif "launch process" in text:
            refs.append("unmapped launch API")
    return f"{labels(components)} / {'+'.join(refs) or 'unknown'}"


def message_details(test, *, dpi=False, blocked=False):
    matches, codes = set(), set()
    launch_counts = Counter()
    diagnostics = []
    messages = 0
    for element in test.iter():
        tag = local_name(element.tag)
        if tag == "MESSAGE":
            messages += 1
            if blocked and messages <= 100:
                launch_counts[launch_evidence(element)] += 1
            if dpi and messages <= 6:
                diagnostics.append(dpi_message(element, messages))
        if tag in {"MESSAGE", "ERROR", "WARNING", "TEXT", "DETAIL", "DESCRIPTION_TEXT"}:
            text = " ".join((element.text or "", field(element, "TEXT"),
                             field(element, "MESSAGE"))).lower()
            for hint, patterns in HINTS.items():
                if any(p in text for p in patterns):
                    matches.add(hint)
        # Only explicitly identified, fixed-width HRESULTs. Never scan free text for hex.
        if tag in {"TEST", "MESSAGE", "ERROR", "WARNING"}:
            for key in ("HRESULT", "ERRORCODE", "ERROR_CODE"):
                code = field(element, key)
                if len(codes) < 3 and re.fullmatch(r"0X[89A-F][0-9A-F]{7}", code):
                    codes.add(f"0x{code[2:]}")
    if dpi and messages > len(diagnostics):
        diagnostics.append("additional DPI messages omitted")
    if blocked:
        diagnostics.extend(f"{pair} x{count}" for pair, count in launch_counts.most_common(50))
        if len(launch_counts) > 50 or messages > 100:
            diagnostics.append("additional launch messages omitted")
    return [f"messages {messages}", *sorted(matches), *sorted(codes), *diagnostics]


def finding(test, group, ordinal, result):
    raw = field(test, "NAME") or field(test, "TEST_NAME") or field(test, "TITLE")
    label = TEST_LABELS.get(normalized(raw), "unrecognized test")
    parts = [f"test {ordinal} {result}", label]
    for key in ("INDEX", "TEST_ID", "ID"):
        value = field(test, key)
        if re.fullmatch("[0-9]{1,5}", value):
            parts.append(f"WACK {key} {int(value)}")
            break
    if group is not None:
        title = GROUPS.get(normalized(field(group, "TITLE")))
        if title:
            parts.append(title)
        number = field(group, "NUMBER")
        if re.fullmatch("[0-9]{1,5}", number):
            parts.append(f"requirement {int(number)}")
    optional = field(test, "OPTIONAL")
    parts.append({"TRUE": "optional", "FALSE": "required", "1": "optional",
                  "0": "required"}.get(optional, "requirement status unknown"))
    details = message_details(test, dpi=label == "DPI awareness validation", blocked=label == "Blocked executables")
    return " | ".join([*parts, *details])


def summarize(path, exit_code):
    """Emit allowlisted labels, bounded identifiers and counts only."""
    if not path.is_file():
        return False, ["report missing"]
    if path.stat().st_size > 32 * 1024 * 1024:
        return False, ["report too large"]
    try:
        root = ET.parse(path, parser=ET.XMLParser(target=ReportTree())).getroot()
    except (ET.ParseError, ValueError, LookupError):
        return False, ["invalid report"]
    overall = field(root, "OVERALL_RESULT")
    if root.tag.split("}")[-1].upper() != "REPORT" or overall not in {
        "PASS", "FAIL", "WARNING", "INCOMPLETE"
    }:
        return False, ["unrecognized report"]

    counts = Counter()
    details = []
    groups = {test: group for group in root.iter() if local_name(group.tag) == "REQUIREMENT"
              for test in group if local_name(test.tag) == "TEST"}
    for node in root.iter():
        if node.tag.split("}")[-1].upper() != "TEST":
            continue
        result = field(node, "RESULT")
        if result not in {"PASS", "FAIL", "WARNING", "SKIPPED", "NOT_APPLICABLE", "INCOMPLETE"}:
            result = "UNKNOWN"
        counts[result] += 1
        if result in {"FAIL", "WARNING", "INCOMPLETE", "UNKNOWN"} and len(details) < 30:
            details.append(finding(node, groups.get(node), counts.total(), result))
    totals = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
    # Preserve the kit's verdict separately from our conservative CI gate.
    passed = (exit_code == 0 and overall == "PASS" and counts["PASS"] > 0
              and not any(counts[k] for k in ("FAIL", "WARNING", "UNKNOWN", "INCOMPLETE")))
    return passed, [f"overall {overall}", f"test counts {totals or 'none'}", *details]


def invoke(tool, *args, timeout):
    return subprocess.run(
        [str(tool), *args], cwd=tool.parent, timeout=timeout,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=False,
    ).returncode


def check(tool, full_name, temporary):
    if not tool.is_file() or tool.name.lower() != "appcert.exe":
        return False, ["tool unavailable"]
    stage = "reset"
    try:
        with tempfile.TemporaryDirectory(dir=temporary) as work:
            report = Path(work) / "results.xml"
            code = invoke(tool, "reset", timeout=60)
            if code:
                return False, [f"reset failed (exit {code})"]
            stage = "test"
            code = invoke(tool, "test", "-packagefullname", full_name,
                          "-reportoutputpath", str(report), timeout=900)
            stage = "report"
            passed, lines = summarize(report, code)
            return passed, [f"test exit {code}", *lines]
    except subprocess.TimeoutExpired:
        return False, [f"{stage} timed out"]
    except OSError:
        return False, [f"{stage} tool or filesystem error"]


def activation_context(exe):
    """Read resource #1 from an unpackaged caller, without running the executable."""
    class ActCtx(ctypes.Structure):
        _fields_ = [
            ("size", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("source", ctypes.c_wchar_p),
            ("arch", ctypes.c_uint16), ("language", ctypes.c_uint16), ("directory", ctypes.c_void_p),
            ("resource", ctypes.c_void_p), ("application", ctypes.c_void_p), ("module", ctypes.c_void_p),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateActCtxW.restype = ctypes.c_void_p
    # ACTCTX_FLAG_RESOURCE_NAME_VALID and CREATEPROCESS_MANIFEST_RESOURCE_ID.
    spec = ActCtx(ctypes.sizeof(ActCtx), 8, str(exe), 0, 0, None, 1)
    handle = ctypes.c_void_p(kernel.CreateActCtxW(ctypes.byref(spec)))
    if handle.value == ctypes.c_void_p(-1).value:
        return f"CreateActCtxW error {ctypes.get_last_error()}"
    try:
        value = ctypes.create_unicode_buffer(128)
        namespace = "http://schemas.microsoft.com/SMI/2016/WindowsSettings"
        if not kernel.QueryActCtxSettingsW(0, handle, namespace, "dpiAwareness", value, len(value), None):
            return f"QueryActCtxSettingsW error {ctypes.get_last_error()}"
        return "PerMonitorV2" if value.value == "PerMonitorV2" else "unexpected declaration"
    finally:
        kernel.ReleaseActCtx(handle)


def dpi_evidence(installed, sdk, temporary):
    """Compare two SHA256-matched paths independently of WACK's verdict."""
    built = Path("dist/PromptChord/PromptChord.exe").absolute()
    lines = [f"external activation context ({label}) {activation_context(path)}"
             for label, path in (("build", built), ("installed", installed))]
    try:
        with tempfile.TemporaryDirectory(dir=temporary) as work:
            output = Path(work) / "embedded.manifest"
            code = invoke(sdk / "mt.exe", "-nologo", f"-inputresource:{installed};#1",
                          "-validate_manifest", f"-out:{output}", timeout=30)
            if code or not output.is_file():
                return False, [*lines, "installed manifest SDK validation failed"]
            root = ET.parse(output, parser=ET.XMLParser(target=ReportTree())).getroot()
            ns = {"a": "urn:schemas-microsoft-com:asm.v3",
                  "d": "http://schemas.microsoft.com/SMI/2016/WindowsSettings"}
            if root.findtext("a:application/a:windowsSettings/d:dpiAwareness", namespaces=ns) != "PerMonitorV2":
                return False, [*lines, "installed manifest missing expected PMv2"]
            return True, [*lines, "installed manifest SDK validation passed (PerMonitorV2)"]
    except (OSError, ValueError, ET.ParseError, subprocess.TimeoutExpired):
        return False, [*lines, "installed manifest SDK validation unavailable"]


def main():
    if (os.name != "nt" or os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("PHASE8H_RUNNER") != "github-hosted"
            or os.getenv("GITHUB_REF") != "refs/heads/store/msix-packaging"
            or len(sys.argv) != 3 or not re.fullmatch(
                r"Local\.WindowsPromptEnhancer_1\.0\.0\.0_x64__[a-z0-9]{13}", sys.argv[1])):
        raise SystemExit("Expected the provisional package on the hosted Windows test job.")
    passed, lines = check(Path(os.getenv("PHASE8H_APPCERT", "")), sys.argv[1], os.environ["RUNNER_TEMP"])
    valid, evidence = dpi_evidence(Path(sys.argv[2]) / "PromptChord.exe",
                                   Path(os.environ["SDK_BIN"]), os.environ["RUNNER_TEMP"])
    lines.extend(evidence)
    passed = passed and valid
    lines.append("CI gate passed" if passed else "CI gate failed or incomplete")
    Path("build/wack-summary.md").write_text(
        "".join(f"- WACK {line}\n" for line in lines), encoding="ascii")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
