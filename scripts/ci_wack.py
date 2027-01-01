"""Run the installed-package WACK suite on disposable Windows CI only."""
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


def field(node, key):
    for name, value in node.attrib.items():
        if name.upper() == key:
            return value.strip().upper()
    for child in node:
        if child.tag.split("}")[-1].upper() == key:
            return (child.text or "").strip().upper()
    return ""


def summarize(path, exit_code):
    """Never copy XML, messages, paths, test names or exception text to CI."""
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
    for node in root.iter():
        if node.tag.split("}")[-1].upper() != "TEST":
            continue
        result = field(node, "RESULT")
        if result not in {"PASS", "FAIL", "WARNING", "SKIPPED", "NOT_APPLICABLE", "INCOMPLETE"}:
            result = "UNKNOWN"
        counts[result] += 1
        if result in {"FAIL", "WARNING", "INCOMPLETE", "UNKNOWN"} and len(details) < 30:
            # Include only fixed categories. Never echo arbitrary XML labels.
            label = field(node, "NAME") or field(node, "TEST_NAME")
            category = next((item for item in (
                "manifest", "crash", "debug", "performance", "supported api",
                "binary", "security", "platform", "resources", "capability",
                "package", "signature", "launch", "install"
            ) if item in label.lower()), "other")
            details.append(f"test {counts.total()} ({category}) {result}")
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


def main():
    if (os.name != "nt" or os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("PHASE8H_RUNNER") != "github-hosted"
            or os.getenv("GITHUB_REF") != "refs/heads/store/msix-packaging"
            or len(sys.argv) != 2 or not re.fullmatch(
                r"Local\.WindowsPromptEnhancer_1\.0\.0\.0_x64__[a-z0-9]{13}", sys.argv[1])):
        raise SystemExit("Expected the provisional package on the hosted Windows test job.")
    passed, lines = check(Path(os.getenv("PHASE8H_APPCERT", "")), sys.argv[1], os.environ["RUNNER_TEMP"])
    lines.append("CI gate passed" if passed else "CI gate failed or incomplete")
    Path("build/wack-summary.md").write_text(
        "".join(f"- WACK {line}\n" for line in lines), encoding="ascii")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
