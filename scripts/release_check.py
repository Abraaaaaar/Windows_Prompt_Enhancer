"""Verify the Windows x64 release environment. Network access is opt-in."""
import argparse
import json
import platform
import re
import subprocess
import sys
import sysconfig
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from pathlib import Path
from urllib.request import urlopen

LOCK = Path(__file__).resolve().parents[1] / "requirements-release.lock"


def parse_lock(text):
    pins = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([a-z0-9-]+)==([0-9][a-zA-Z0-9.]+) --hash=sha256:([a-f0-9]{64})", line)
        if not match or match[1] in pins:
            raise ValueError("Invalid or duplicate release pin")
        pins[match[1]] = (match[2], match[3])
    if not pins:
        raise ValueError("Empty release lock")
    return pins


def drift(pins, installed):
    return [name for name in sorted(set(pins) | set(installed))
            if name not in pins or installed.get(name) != pins[name][0]]


def wheel_notices(pins):
    """Collect license texts from the full build environment, including tools."""
    sections = ["PromptChord Windows build environment (includes build and test tools)"]
    for name, (version, _) in sorted(pins.items()):
        dist = metadata.distribution(name)
        files = sorted(f for f in dist.files or [] if f.parts[0].endswith(".dist-info")
                       and f.name.lower().startswith(("license", "licence", "copying", "notice")))
        if not files:
            raise ValueError(f"Review missing wheel notices for {name}")
        for path in files:
            sections.append(f"--- {name} {version} / {path} ---\n{path.read_text(encoding='utf-8')}")
    return "\n\n".join(sections)


def check_environment():
    if (platform.python_implementation(), platform.python_version(), sysconfig.get_platform()) != (
        "CPython", "3.13.13", "win-amd64"
    ):
        raise SystemExit("Release target requires CPython 3.13.13 Windows x64.")
    pins = parse_lock(LOCK.read_text(encoding="ascii"))
    installed = {re.sub(r"[-_.]+", "-", d.name.lower()): d.version for d in metadata.distributions()}
    installed.pop("windows-prompt-enhancer", None)  # Local source tree, not a dependency.
    changed = drift(pins, installed)
    if changed:
        raise SystemExit("Release dependency mismatch: " + ", ".join(changed))
    subprocess.run([sys.executable, "-m", "pip", "--isolated", "check"], check=True)
    print(f"Matched {len(pins)} release dependencies.")
    return pins


def findings(data, digest):
    issues = []
    if not any(f["filename"].endswith(".whl") and not f["yanked"] and f["digests"]["sha256"] == digest
               for f in data["urls"]):
        issues.append("missing or yanked wheel")
    for item in data["vulnerabilities"]:
        if not item.get("withdrawn"):
            ids = [item["id"], *item.get("aliases", [])]
            issues.append(next((i for i in ids if i.startswith("CVE-")), item["id"]))
    return sorted(set(issues))


def audit_one(entry):
    name, (version, digest) = entry
    try:
        with urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=15) as response:
            return name, findings(json.load(response), digest)
    except (OSError, ValueError, KeyError, TypeError):
        return name, ["incomplete PyPI lookup"]


def audit():
    pins = parse_lock(LOCK.read_text(encoding="ascii"))
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = dict(pool.map(audit_one, pins.items()))
    print(f"Checked {len(results)} locked releases against PyPI.")
    for name, issues in results.items():
        if issues:
            print(name, pins[name][0], ", ".join(issues))
    return int(any(results.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", action="store_true", help="Check locked wheel hashes and advisories at PyPI")
    parser.add_argument("--notices", action="store_true", help="Generate wheel notices under build/")
    args = parser.parse_args()
    if args.audit:
        sys.exit(audit())
    pins = check_environment()
    if args.notices:
        output = LOCK.parent / "build" / "Python-Wheel-Notices.txt"
        output.parent.mkdir(exist_ok=True)
        output.write_text(wheel_notices(pins), encoding="utf-8", newline="\n")
