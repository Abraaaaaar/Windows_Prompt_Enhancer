"""Local credential checks. Never return the match or include it in diagnostics."""
import re


class SensitiveSettingError(ValueError):
    """A setting looks like a credential."""


_CREDENTIAL = re.compile(
    r"AIza[\w-]{20,}|-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    r"|\b(?:gh[pousr]_|github_pat_|glpat-|sk-|xox[baprs]-)[A-Za-z0-9_-]{20,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    r"|eyJ[\w-]{8,}\.eyJ[\w-]{6,}\.[\w-]{8,}"
    r"|(?i:\bauthorization[ \t]*:[ \t]*(?:basic|bearer)[ \t]+[A-Za-z0-9._~+/=-]{8,})"
    r"|(?i:\bbearer[ \t]+[A-Za-z0-9._~+/=-]{20,})"
    r"|(?i:\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"password|passwd|aws_secret_access_key)\b['\"]?[ \t]*[:=][ \t]*['\"]?"
    r"(?!\$\{)[^\s'\"<>{},;]{8,})"
    r"|(?i:\b[a-z][a-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@)"
)


def contains_credential(text: str, stored_key: str = "") -> bool:
    return bool((stored_key and stored_key in text) or _CREDENTIAL.search(text))
