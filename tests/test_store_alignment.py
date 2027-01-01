"""Check local submission copy without contacting Partner Center or Gemini."""
from pathlib import Path

from prompt_enhancer.config import AppConfig, PRIVACY_NOTICE_VERSION
from prompt_enhancer.credentials import PRIVACY_NOTICE_TEXT
from prompt_enhancer.sensitive import contains_credential


DOCS = Path(__file__).resolve().parents[1] / "docs"


def document(name):
    return (DOCS / name).read_text(encoding="utf-8")


def test_previous_notice_requires_explicit_renewal():
    settings = AppConfig(privacy_notice_accepted=True).to_dict()
    assert PRIVACY_NOTICE_VERSION == 3
    assert AppConfig.from_dict(settings).privacy_notice_accepted
    settings["privacy_notice_version"] = 2
    assert not AppConfig.from_dict(settings).privacy_notice_accepted
    assert f"notice v{PRIVACY_NOTICE_VERSION}" in PRIVACY_NOTICE_TEXT
    assert f"Notice version {PRIVACY_NOTICE_VERSION}" in document("privacy.md")


def test_core_disclosures():
    for text in [PRIVACY_NOTICE_TEXT, document("privacy.md"), document("store-listing.md"),
                 document("store-reviewer-notes.md")]:
        normalized = " ".join(text.split())
        for term in ("Gemini", "10 minutes", "EEA", "Switzerland", "UK", "clipboard",
                     "support.promptchord@gmail.com", "GitHub"):
            assert term in normalized
        assert not contains_credential(text)


def test_store_fields_and_shortcuts():
    notes = document("store-reviewer-notes.md")
    listing = document("store-listing.md")
    justification = notes.split("## Restricted capability justification")[1].split("##")[0].strip()
    assert "runFullTrust" in justification and len(justification) <= 500
    assert len(listing.split("## Short description")[1].split("##")[0].strip()) <= 200
    keys = AppConfig().hotkeys
    for shortcut in (keys.general_mode, keys.coding_mode, keys.undo):
        assert shortcut in notes.lower() and shortcut in listing.lower()
    assert keys.exit_app in notes.lower() and keys.pause_toggle in notes.lower()
