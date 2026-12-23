"""Windows Credential Manager helper for BYOK Gemini API key storage.

Security rules enforced:
- API keys are stored exclusively in Windows Credential Manager via `keyring`
  (WinVaultKeyring). Plaintext `.env` or fallback plaintext keyring backends are
  explicitly rejected.
- Never prints or logs the raw API key.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from typing import Optional

import keyring
from keyring.backends import Windows as WindowsKeyringBackend

SERVICE_NAME = "WindowsPromptEnhancer"
ACCOUNT_NAME = "gemini_api_key"

PRIVACY_DISCLOSURE = """
========================================================================
PRIVACY NOTICE — EXTERNAL LLM API TRANSMISSION
========================================================================
Windows Prompt Enhancer sends ONLY text you explicitly select and submit
via a refinement hotkey (or Phase 0 benchmark prompts) over HTTPS to
Google's Gemini API using your own API key (BYOK).

- Your API key is stored in Windows Credential Manager (never in .env).
- No background keystroke logging is performed.
- Do not submit passwords, secrets, or restricted confidential data.
========================================================================
""".strip()


class InsecureCredentialBackendError(RuntimeError):
    """Raised if keyring is not backed by Windows Credential Manager."""


def ensure_windows_credential_backend() -> str:
    """Verify keyring resolves to Windows Credential Manager (WinVaultKeyring)."""
    backend = keyring.get_keyring()
    backend_name = type(backend).__name__
    if not isinstance(backend, WindowsKeyringBackend.WinVaultKeyring):
        raise InsecureCredentialBackendError(
            f"Refusing non-Windows-Vault keyring backend '{backend_name}'. "
            "Windows Credential Manager (WinVaultKeyring) is required."
        )
    return backend_name


def set_api_key(api_key: str) -> None:
    """Store a non-empty Gemini API key in Windows Credential Manager."""
    ensure_windows_credential_backend()
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("API key cannot be empty.")
    keyring.set_password(SERVICE_NAME, ACCOUNT_NAME, cleaned)


def get_api_key() -> Optional[str]:
    """Retrieve the Gemini API key from Windows Credential Manager, or None."""
    ensure_windows_credential_backend()
    val = keyring.get_password(SERVICE_NAME, ACCOUNT_NAME)
    if val is None:
        return None
    cleaned = val.strip()
    return cleaned if cleaned else None


def delete_api_key() -> bool:
    """Delete the stored Gemini API key from Windows Credential Manager."""
    ensure_windows_credential_backend()
    if get_api_key() is None:
        return False
    keyring.delete_password(SERVICE_NAME, ACCOUNT_NAME)
    return True


def has_api_key() -> bool:
    """Return True if a non-empty API key is stored in Windows Credential Manager."""
    return get_api_key() is not None


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Manage BYOK Gemini API key in Windows Credential Manager."
    )
    parser.add_argument(
        "action",
        choices=("status", "set", "delete"),
        help="Check key status, securely store a key, or remove the stored key.",
    )
    args = parser.parse_args(argv)

    backend_name = ensure_windows_credential_backend()

    if args.action == "status":
        present = has_api_key()
        print(f"Credential backend : {backend_name}")
        print(f"Service / Account  : {SERVICE_NAME} / {ACCOUNT_NAME}")
        print(f"API key configured : {'YES' if present else 'NO'}")
        return 0

    if args.action == "set":
        print(PRIVACY_DISCLOSURE)
        consent = input("\nDo you acknowledge external API transmission? [y/N]: ").strip().lower()
        if consent not in ("y", "yes"):
            print("Cancelled. API key was not stored.")
            return 1
        key = getpass.getpass("Enter your Gemini API key (input hidden): ").strip()
        if not key:
            print("Error: Empty API key; nothing stored.")
            return 1
        set_api_key(key)
        print(f"Stored API key securely in Windows Credential Manager ({backend_name}).")
        return 0

    if args.action == "delete":
        removed = delete_api_key()
        print("Removed API key from Windows Credential Manager." if removed else "No stored API key found.")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
