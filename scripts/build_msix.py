"""Build an unsigned x64 MSIX after running build_exe.py --onedir.

Run scripts/build_msix.py --makeappx PATH with the x64 Windows SDK MakeAppx.
No certificate, registration, installation, or Store account is required.
"""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from prompt_enhancer.tray import create_tray_icon_image

ROOT = Path(__file__).resolve().parents[1]
APP = "PromptChord"


def render_manifest(version: str, identity: dict[str, str] | None = None) -> str:
    if not re.fullmatch(r"[1-9][0-9]{0,4}(?:\.(?:0|[1-9][0-9]{0,4})){2}\.0", version):
        raise ValueError("Use a Store version such as 1.0.0.0 with a nonzero major and zero revision")
    if max(map(int, version.split("."))) > 65535:
        raise ValueError("Version component exceeds 65535")
    template = (ROOT / "scripts" / "AppxManifest.xml.in").read_text(encoding="utf-8")
    template = template.replace("@VERSION@", version)
    if identity is None:
        return template
    fields = {"Name", "Publisher", "PublisherDisplayName"}
    if not isinstance(identity, dict) or set(identity) != fields:
        raise ValueError("Provide exactly Name, Publisher and PublisherDisplayName from Partner Center")
    if any(not isinstance(v, str) or not v.strip() or v != v.strip() for v in identity.values()):
        raise ValueError("Partner Center fields must be nonempty without surrounding whitespace")
    if not identity["Publisher"].startswith("CN="):
        raise ValueError("Use the exact Publisher distinguished name")
    for _, (prefix, uri) in ET.iterparse(ROOT / "scripts" / "AppxManifest.xml.in", events=("start-ns",)):
        ET.register_namespace(prefix, uri)
    root = ET.fromstring(template)
    node = root.find("{*}Identity")
    display = root.find("{*}Properties/{*}PublisherDisplayName")
    for key in ("Name", "Publisher"):
        if identity[key] == node.get(key):
            raise ValueError(f"Replace provisional {key}")
        node.set(key, identity[key])
    if identity["PublisherDisplayName"] == display.text:
        raise ValueError("Replace provisional PublisherDisplayName")
    display.text = identity["PublisherDisplayName"]
    return ET.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8")


def _system_runtime_files(directory, names):
    # The MSIX targets Windows 10 build 19041+. PyInstaller may collect a
    # downlevel UCRT redistributable from an unrelated directory on PATH.
    # Keep VC runtime libraries and every application-specific dependency.
    if Path(directory) != ROOT / "dist" / APP / "_internal":
        return []
    return [name for name in names if re.fullmatch(
        r"ucrtbase\.dll|api-ms-win-(?:core|crt)-[a-z0-9-]+-l\d+-\d+-\d+\.dll", name, re.I)]


def stage(folder: Path, manifest: str) -> None:
    shutil.copytree(ROOT / "dist" / APP, folder, ignore=_system_runtime_files)
    if not (folder / f"{APP}.exe").is_file():
        raise FileNotFoundError("Run scripts/build_exe.py --onedir first")
    assets = folder / "Assets"
    assets.mkdir()
    for size in (44, 50, 150):
        create_tray_icon_image(size=size).save(assets / f"Logo{size}.png")
    (folder / "AppxManifest.xml").write_text(manifest, encoding="utf-8")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(source: Path, unpacked: Path, package: Path) -> None:
    with zipfile.ZipFile(package) as archive:
        names = {name.lower() for name in archive.namelist()}
        if "appxsignature.p7x" in names or "appxblockmap.xml" not in names:
            raise ValueError("Expected an unsigned package with a block map")
        if bad := archive.testzip():
            raise ValueError(f"CRC failure: {bad}")
    files = [path for path in source.rglob("*") if path.is_file()]
    for path in files:
        relative = path.relative_to(source)
        if digest(path) != digest(unpacked / relative):
            raise ValueError(f"Package content mismatch: {relative}")
    print(f"Verified {len(files)} staged files against unpacked MSIX")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--makeappx", default="makeappx.exe")
    parser.add_argument("--store-identity", type=Path, help="Local JSON with assigned Partner Center fields")
    parser.add_argument("--package-version", help="Four-part MSIX version, independent of source version")
    args = parser.parse_args()
    with (ROOT / "pyproject.toml").open("rb") as stream:
        source_version = tomllib.load(stream)["project"]["version"]
    version = args.package_version or ("1.0.0.0" if source_version.startswith("0.") else source_version + ".0")
    identity = json.loads(args.store_identity.read_text(encoding="utf-8-sig")) if args.store_identity else None
    if args.store_identity and not isinstance(identity, dict):
        parser.error("Expected a Partner Center identity JSON object")
    manifest = render_manifest(version, identity)
    label = "candidate" if identity else "provisional"
    if not identity:
        print("Local test identity only. Do not upload this package.")
    output = ROOT / "dist" / f"{APP}_{version}_x64_{label}_unsigned.msix"
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
        source = Path(tmp) / "stage"
        unpacked = Path(tmp) / "unpacked"
        package = Path(tmp) / output.name
        stage(source, manifest)
        for action, folder in (("pack", source), ("unpack", unpacked)):
            subprocess.run(
                [args.makeappx, action, "/d", folder, "/p", package, "/o"],
                check=True,
            )
        verify(source, unpacked, package)
        package.replace(output)
    checksum = digest(output)
    output.with_suffix(".msix.sha256").write_text(
        f"{checksum}  {output.name}\n", encoding="ascii"
    )
    print(output, checksum)


if __name__ == "__main__":
    main()
