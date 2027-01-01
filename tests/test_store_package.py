from xml.etree import ElementTree as ET

import pytest

from scripts.build_msix import render_manifest


def test_stage_uses_system_ucrt_without_modifying_standalone(tmp_path, monkeypatch):
    from scripts import build_msix

    source = tmp_path / "dist" / "PromptChord"
    internal = source / "_internal"
    internal.mkdir(parents=True)
    (source / "PromptChord.exe").touch()
    excluded = {"UCRTBASE.dll", "api-ms-win-crt-process-l1-1-0.dll", "api-ms-win-core-file-l2-1-0.dll"}
    kept = {"VCRUNTIME140.dll", "python313.dll", "tcl86t.dll", "win32api.pyd", "api-ms-custom.dll"}
    for name in kept | excluded:
        (internal / name).touch()
    manifest = render_manifest("1.0.0.0")
    monkeypatch.setattr(build_msix, "ROOT", tmp_path)
    staged = tmp_path / "staged"
    build_msix.stage(staged, manifest)
    assert {p.name for p in (staged / "_internal").iterdir()} == kept
    assert {p.name for p in internal.iterdir()} == kept | excluded


def test_store_identity_escapes_xml_and_preserves_capabilities():
    assigned = {"Name": "Example.PromptChord", "Publisher": "CN=Test & Co",
                "PublisherDisplayName": "Example & Co"}
    manifest = render_manifest("1.0.0.0", assigned)
    assert "Local Packaging Test" not in manifest
    root = ET.fromstring(manifest)
    assert root.find("{*}Identity").get("Publisher") == assigned["Publisher"]
    assert root.find("{*}Identity").get("Name") == assigned["Name"]
    assert root.findtext(".//{*}PublisherDisplayName") == assigned["PublisherDisplayName"]
    assert root.find(".//{*}Capability").get("Name") == "runFullTrust"
    assert 'xmlns:rescap=' in manifest and 'xmlns:uap=' in manifest
    assert "Local Packaging Test" in render_manifest("1.0.0.0")


@pytest.mark.parametrize("version", ["0.1.0.0", "1.0.1", "1.0.0.1", "1.0.65536.0", "../test"])
def test_invalid_store_version(version):
    with pytest.raises(ValueError):
        render_manifest(version)


@pytest.mark.parametrize("identity", [
    {}, {"Name": "Example"},
    {"Name": "Local.WindowsPromptEnhancer", "Publisher": "CN=Test", "PublisherDisplayName": "Test"},
    {"Name": "Example", "Publisher": "CN=Local Packaging Test", "PublisherDisplayName": "Test"},
    {"Name": "Example", "Publisher": "CN=Test", "PublisherDisplayName": "Local Packaging Test"},
])
def test_placeholder_identity_rejected(identity):
    with pytest.raises(ValueError):
        render_manifest("1.0.0.0", identity)
