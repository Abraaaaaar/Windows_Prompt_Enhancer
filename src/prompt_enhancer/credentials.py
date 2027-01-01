"""Windows Credential Manager integration, privacy disclosure, and safe logging.

Security invariants:
- API keys are stored exclusively in Windows Credential Manager (WinVaultKeyring).
- Plaintext `.env` API keys and insecure fallback keyring backends are prohibited.
- No prompt inputs, refined outputs, or API keys may be written to persistent logs.
"""

from __future__ import annotations

import logging
from typing import Optional

import keyring
from keyring.backends import Windows as WindowsKeyringBackend

from prompt_enhancer.sensitive import contains_credential

SERVICE_NAME = "WindowsPromptEnhancer"
ACCOUNT_NAME = "gemini_api_key"

PRIVACY_NOTICE_TEXT = (
    "PromptChord privacy notice v3 · Abrar Labib\n"
    "Use Gemini only for professional or business purposes, age 18+ in a supported region. "
    "The EEA, Switzerland and UK require paid Gemini API services. Your usage may incur charges.\n\n"
    "A refinement hotkey sends selected text and mode instructions (including custom prompts) "
    "to Google over HTTPS using your key. Auto-select is off by default. In supported fields "
    "of listed apps, it asks each time before selecting and sending the entire field. "
    "Refreshing models also contacts Google. AI output may replace "
    "your selection automatically. Check it for mistakes or harmful content.\n\n"
    "Never submit secrets, personal or confidential information. Google may use unpaid inputs "
    "and outputs for product improvement and human review. Paid services may retain data for "
    "safety and legal purposes. Settings and custom instructions are saved locally. Your key "
    "is stored in Windows Credential Manager. Other apps and clipboard history may retain copies. "
    "Undo text and manual insertion dialogs expire after 10 minutes.\n\n"
    "In Safety & system you can withdraw consent, remove the key separately or report AI output. "
    "Withdrawal stops new requests and clears undo and pending results. It cannot recall data "
    "already sent. GitHub reports are public. For private help, email support.promptchord@gmail.com."
)



class InsecureCredentialBackendError(RuntimeError):
    """Raised if keyring is not backed by Windows Credential Manager."""


class CredentialNotConfiguredError(RuntimeError):
    """Raised when the user's BYOK Gemini API key is missing from Credential Manager."""


class RedactingLogFilter(logging.Filter):
    """Mask recognized credentials and omit exception payloads on the app handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        # Check the rendered message so split arguments and mappings cannot bypass masking.
        try:
            message = record.getMessage()
        except Exception:
            message = "[Invalid log message]"
        record.msg = "[REDACTED_KEY]" if contains_credential(message) else message
        record.args = ()
        record.exc_info = record.exc_text = record.stack_info = None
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
