import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from scripts import release_check as release
from scripts.build_exe import build_pyinstaller_command


def test_direct_requirements_covered():
    pins = release.parse_lock(release.LOCK.read_text())
    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    requirements = data["project"]["dependencies"] + data["build-system"]["requires"]
    for group in data["project"]["optional-dependencies"].values():
        requirements.extend(group)
    for spec in requirements:
        req = Requirement(spec)
        assert pins[canonicalize_name(req.name)][0] in req.specifier


@pytest.mark.parametrize("value", ["", "a>=1", "a==1", "a==1 --hash=sha256:bad",
                                   ("a==1 --hash=sha256:" + "a" * 64 + "\n") * 2])
def test_lock_rejects_unverified_or_duplicate_entries(value):
    with pytest.raises(ValueError):
        release.parse_lock(value)


def test_missing_extra_and_wrong_versions():
    assert release.drift({"a": ("1", ""), "b": ("2", "")}, {"b": "1", "c": "3"}) == ["a", "b", "c"]


def test_advisories_and_artifact_drift():
    wheel = {"filename": "a.whl", "yanked": False, "digests": {"sha256": "abc"}}
    data = {"urls": [wheel], "vulnerabilities": [{"id": "old", "withdrawn": "date"}]}
    assert not release.findings(data, "abc")
    assert release.findings(data, "different")
    wheel["yanked"] = True
    data["vulnerabilities"].extend({"id": name, "aliases": ["CVE-test"]} for name in ("one", "two"))
    assert release.findings(data, "abc") == ["CVE-test", "missing or yanked wheel"]


def test_packager_excludes_unused_image_math():
    cmd = build_pyinstaller_command(onedir=True)
    excluded = {cmd[i + 1] for i, item in enumerate(cmd) if item == "--exclude-module"}
    assert {"PIL.ImageMath", "PIL._imagingmath"} <= excluded
