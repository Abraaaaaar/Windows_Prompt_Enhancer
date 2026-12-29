"""Local thinking policy. 'default' omits thinking_config and lets the API decide."""

SUPPORTED_THINKING_LEVELS = ("minimal", "low", "medium", "high", "default")
_STANDARD = ("low", "medium", "high", "default")

# Explicit text model IDs only. A newly discovered model may have different limits.
# https://aistudio.google.com/docs/thinking
_LEVELS = {
    "gemini-3.8-flash": _STANDARD,
    "gemini-3.6-flash": SUPPORTED_THINKING_LEVELS,
    "gemini-3.5-flash-lite": SUPPORTED_THINKING_LEVELS,
    "gemini-3.1-flash-lite": SUPPORTED_THINKING_LEVELS,
    "gemini-3.1-pro-preview": _STANDARD,
    "gemini-3-flash-preview": SUPPORTED_THINKING_LEVELS,
    "gemini-3-pro-preview": ("low", "high", "default"),
    "gemini-2.5-flash": SUPPORTED_THINKING_LEVELS,
    "gemini-2.5-flash-lite": SUPPORTED_THINKING_LEVELS,
    "gemini-2.5-pro": _STANDARD,
}


def thinking_options(model: str) -> tuple[str, ...]:
    key = model.strip().lower().removeprefix("models/")
    return _LEVELS.get(key, ("default",))


def compatible_level(model: str, level: str) -> str:
    """Repair saved or pending settings only. Requests must pass strict validation."""
    options = thinking_options(model)
    return level if level in options else options[0]


def validate_thinking(model: str, level: str) -> None:
    if not model.strip():
        raise ValueError("A model name is required.")
    options = thinking_options(model)
    if level not in options:
        raise ValueError(f"Unsupported thinking level for {model}. Choose from: {', '.join(options)}.")
