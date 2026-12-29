"""Windows Credential Manager integration, privacy disclosure, and safe logging.

Security invariants:
- API keys are stored exclusively in Windows Credential Manager (WinVaultKeyring).
- Plaintext `.env` API keys and insecure fallback keyring backends are prohibited.
- No prompt inputs, refined outputs, or API keys may be written to persistent logs.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

import keyring
from keyring.backends import Windows as WindowsKeyringBackend

SERVICE_NAME = "WindowsPromptEnhancer"
ACCOUNT_NAME = "gemini_api_key"

PRIVACY_NOTICE_TEXT = (
    "Use Gemini only for professional or business purposes, age 18+ in a supported region. "
    "The EEA, Switzerland and UK require paid Gemini API services. Your usage may incur charges.\n\n"
    "A refinement hotkey sends selected text and mode instructions (including custom prompts) "
    "to Google over HTTPS using your key. Optional auto-select can send the entire field or "
    "document in listed apps. Refreshing models also contacts Google. AI output may replace "
    "your selection automatically. Check it for mistakes or harmful content.\n\n"
    "Never submit secrets, personal or confidential information. Google may use unpaid inputs "
    "and outputs for product improvement and human review. Paid services may retain data for "
    "safety and legal purposes. Settings and custom instructions are saved locally. Your key "
    "is stored in Windows Credential Manager. Clipboard data may be visible to other apps.\n\n"
    "In Safety & system you can withdraw consent, remove the key separately or report AI output. "
    "Withdrawal stops future requests. It cannot recall data already sent."
)

# Defensive pattern to scrub accidental secret tokens if a third-party library logs them.
_API_KEY_PATTERN = re.compile(r"AIza[0-9A-Za-z\-_]{20,}")


class InsecureCredentialBackendError(RuntimeError):
    """Raised if keyring is not backed by Windows Credential Manager."""


class CredentialNotConfiguredError(RuntimeError):
    """Raised when the user's BYOK Gemini API key is missing from Credential Manager."""


class RedactingLogFilter(logging.Filter):
    """Ensures API keys or raw payloads are never emitted to log streams."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _API_KEY_PATTERN.sub("[REDACTED_KEY]", record.msg)
        if record.args:
            sanitized = []
            for arg in record.args if isinstance(record.args, tuple) else (record.args,):
                if isinstance(arg, str):
                    sanitized.append(_API_KEY_PATTERN.sub("[REDACTED_KEY]", arg))
                else:
                    sanitized.append(arg)
            record.args = tuple(sanitized)
        return True


def configure_safe_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure console-only metadata logging (zero disk log files, zero prompt payloads)."""
    logger = logging.getLogger("prompt_enhancer")
    logger.setLevel(level)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        handler.addFilter(RedactingLogFilter())
        logger.addHandler(handler)
    return logger


class CredentialManager:
    """Manages the BYOK Gemini API key inside Windows Credential Manager."""

    def __init__(
        self,
        service_name: str = SERVICE_NAME,
        account_name: str = ACCOUNT_NAME,
    ) -> None:
        self.service_name = service_name
        self.account_name = account_name

    @staticmethod
    def ensure_windows_vault_backend() -> str:
        backend = keyring.get_keyring()
        backend_name = type(backend).__name__
        if not isinstance(backend, WindowsKeyringBackend.WinVaultKeyring):
            raise InsecureCredentialBackendError(
                f"Refusing insecure/non-Windows keyring backend '{backend_name}'. "
                "Windows Credential Manager (WinVaultKeyring) is required."
            )
        return backend_name

    def get_api_key(self) -> Optional[str]:
        self.ensure_windows_vault_backend()
        value = keyring.get_password(self.service_name, self.account_name)
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None

    def require_api_key(self) -> str:
        key = self.get_api_key()
        if not key:
            raise CredentialNotConfiguredError(
                "No Gemini API key is configured in Windows Credential Manager."
            )
        return key

    def has_api_key(self) -> bool:
        return self.get_api_key() is not None

    def set_api_key(self, api_key: str) -> None:
        self.ensure_windows_vault_backend()
        cleaned = api_key.strip()
        if not cleaned:
            raise ValueError("API key cannot be empty.")
        keyring.set_password(self.service_name, self.account_name, cleaned)

    def delete_api_key(self) -> bool:
        self.ensure_windows_vault_backend()
        if not self.has_api_key():
            return False
        keyring.delete_password(self.service_name, self.account_name)
        return True
