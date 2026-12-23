"""Phase 0 Spike 3: Prompt Quality, Latency, and Cost Benchmark.

Evaluates Gemini Flash via the official `google-genai` SDK across the 24-prompt
Phase 0 benchmark dataset (12 General + 12 Coding/Antigravity).

Guardrails enforced:
- API key retrieved exclusively from Windows Credential Manager (`credential_setup`).
- Input length limit: rejects drafts exceeding `max_input_chars` (default: 8,000).
- Request timeout: enforced via `google.genai.types.HttpOptions` (default: 15s).
- Output validation: rejects empty responses or outputs exceeding `max_output_chars` (12,000).
- Zero persistent logging of user secrets; benchmark report logs metrics and
  structural validation checks.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from spikes.credential_setup import PRIVACY_DISCLOSURE, get_api_key

DEFAULT_MODEL = "gemini-3.8-flash"
DEFAULT_THINKING_LEVEL = "minimal"
DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_MAX_INPUT_CHARS = 8000
DEFAULT_MAX_OUTPUT_CHARS = 12000

THINKING_LEVEL_MAP: Dict[str, Optional[genai_types.ThinkingLevel]] = {
    "default": None,
    "minimal": genai_types.ThinkingLevel.MINIMAL,
    "low": genai_types.ThinkingLevel.LOW,
    "medium": genai_types.ThinkingLevel.MEDIUM,
    "high": genai_types.ThinkingLevel.HIGH,
}

# Conservative default Flash pricing estimates (USD per 1M tokens) — override via CLI flags.
DEFAULT_INPUT_USD_PER_1M = 0.15
DEFAULT_OUTPUT_USD_PER_1M = 0.60

SYSTEM_PROMPTS: Dict[str, str] = {
    "general": (
        "You are an expert prompt editor. Rewrite the user's rough draft into a clear, "
        "well-structured, directly usable prompt.\n"
        "Rules:\n"
        "- Preserve the user's original intent, facts, and constraints faithfully.\n"
        "- Keep length proportional to the task: for very short or simple requests, keep "
        "the rewritten prompt concise (1-4 sentences) and do NOT add unnecessary boilerplate.\n"
        "- For complex or multi-part drafts, organize cleanly with brief headings or bullets.\n"
        "- Do not answer the prompt yourself. Output ONLY the improved prompt text."
    ),
    "coding": (
        "You are an expert software engineering prompt editor for Coding / Antigravity workflows. "
        "Rewrite the user's rough draft into a crisp, actionable engineering prompt.\n"
        "Rules:\n"
        "- Preserve all technical details, languages, libraries, and constraints from the draft.\n"
        "- Structure the output using these exact four section headings:\n"
        "  **Goal**\n"
        "  **Context**\n"
        "  **Constraints**\n"
        "  **Acceptance Criteria**\n"
        "- Keep each section concise and concrete; do not invent contradictory requirements.\n"
        "- Do not write the solution code yourself. Output ONLY the structured prompt."
    ),
}

CODING_REQUIRED_SECTIONS = ("goal", "context", "constraints", "acceptance criteria")


class ValidationError(ValueError):
    """Raised when input or output fails safety/length validation."""


@dataclass
class PromptEvaluation:
    id: str
    mode: str
    category: str
    input_chars: int
    output_chars: int
    bloat_ratio: float
    latency_ms: float
    prompt_tokens: int
    output_tokens: int
    estimated_cost_usd: float
    coding_structure_ok: Optional[bool]
    short_prompt_concise_ok: Optional[bool]
    status: str
    error: str = ""


def validate_input_draft(draft: str, max_input_chars: int = DEFAULT_MAX_INPUT_CHARS) -> str:
    """Validate draft text before sending to the external LLM API."""
    if not isinstance(draft, str) or not draft.strip():
        raise ValidationError("Selected text is empty.")
    if len(draft) > max_input_chars:
        raise ValidationError(
            f"Selected text is {len(draft)} chars, exceeding the {max_input_chars}-char limit."
        )
    return draft


def validate_output_text(output: Optional[str], max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS) -> str:
    """Validate model output before permitting any replacement."""
    if not isinstance(output, str) or not output.strip():
        raise ValidationError("Model returned an empty response.")
    cleaned = output.strip()
    if len(cleaned) > max_output_chars:
        raise ValidationError(
            f"Model output is {len(cleaned)} chars, exceeding the {max_output_chars}-char limit."
        )
    return cleaned


def check_coding_structure(text: str) -> bool:
    """Check that Coding mode output contains Goal, Context, Constraints, Acceptance Criteria."""
    lowered = text.lower()
    for section in CODING_REQUIRED_SECTIONS:
        pattern = rf"(^|\n)\s*(?:#+\s*|\*\*)?{re.escape(section)}(?:\*\*)?\s*:?"
        if not re.search(pattern, lowered):
            return False
    return True


def build_client(api_key: str, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> genai.Client:
    """Build a google-genai client with explicit request timeout (milliseconds)."""
    timeout_ms = int(timeout_seconds * 1000)
    return genai.Client(
        api_key=api_key,
        http_options=genai_types.HttpOptions(timeout=timeout_ms),
    )


def list_flash_models(api_key: str) -> List[Dict[str, object]]:
    """Query Google GenAI API for available Flash models for the current API key."""
    client = build_client(api_key, timeout_seconds=DEFAULT_TIMEOUT_SECONDS)
    models = []
    for model in client.models.list():
        name = getattr(model, "name", "") or ""
        if "flash" in name.lower():
            models.append(
                {
                    "name": name,
                    "display_name": getattr(model, "display_name", ""),
                    "input_token_limit": getattr(model, "input_token_limit", None),
                    "output_token_limit": getattr(model, "output_token_limit", None),
                }
            )
    return models


def build_thinking_config(
    model: str,
    thinking_level: str = DEFAULT_THINKING_LEVEL,
) -> Optional[genai_types.ThinkingConfig]:
    """Build model-appropriate ThinkingConfig for low-latency refinement."""
    level_key = thinking_level.strip().lower()
    if level_key == "default":
        return None
    if level_key not in THINKING_LEVEL_MAP:
        raise ValueError(f"Unsupported thinking level: {thinking_level}")
    # Gemini 2.5 Flash models use numeric thinking_budget (0 = disabled).
    if "gemini-2.5" in model.lower():
        budget = 0 if level_key == "minimal" else (1024 if level_key == "low" else -1)
        return genai_types.ThinkingConfig(thinking_budget=budget)
    return genai_types.ThinkingConfig(thinking_level=THINKING_LEVEL_MAP[level_key])


def enhance_prompt(
    client: genai.Client,
    draft: str,
    mode: str,
    model: str = DEFAULT_MODEL,
    max_input_chars: int = DEFAULT_MAX_INPUT_CHARS,
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
    thinking_level: str = DEFAULT_THINKING_LEVEL,
    max_retries: int = 1,
) -> tuple[str, int, int, float]:
    """Send a validated draft to Gemini Flash and return (refined_text, in_tok, out_tok, latency_ms)."""
    if mode not in SYSTEM_PROMPTS:
        raise ValueError(f"Unknown mode: {mode}")
    validated_draft = validate_input_draft(draft, max_input_chars=max_input_chars)

    thinking_cfg = build_thinking_config(model, thinking_level=thinking_level)
    config = genai_types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPTS[mode],
        temperature=0.3,
        thinking_config=thinking_cfg,
    )

    last_error: Optional[Exception] = None
    response = None
    t0 = time.perf_counter()
    for attempt in range(max_retries + 1):
        try:
            t0 = time.perf_counter()
            response = client.models.generate_content(
                model=model,
                contents=validated_draft,
                config=config,
            )
            break
        except genai_errors.APIError as exc:
            last_error = exc
            code = getattr(exc, "code", None)
            if code in (429, 503) and attempt < max_retries:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise
    if response is None and last_error is not None:
        raise last_error
    latency_ms = (time.perf_counter() - t0) * 1000.0

    refined = validate_output_text(getattr(response, "text", None), max_output_chars=max_output_chars)
    usage = getattr(response, "usage_metadata", None)
    prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
    output_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
    return refined, prompt_tokens, output_tokens, latency_ms


def run_guardrail_dry_checks(
    dataset_path: Path,
    max_input_chars: int = DEFAULT_MAX_INPUT_CHARS,
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
) -> Dict[str, object]:
    """Validate dataset schema, system prompts, and input/output guardrails offline."""
    data = json.loads(dataset_path.read_text(encoding="utf-8"))
    prompts = data.get("prompts", [])
    checks: List[Dict[str, object]] = []

    # 1. Dataset size & mode balance
    gen_count = sum(1 for p in prompts if p.get("mode") == "general")
    code_count = sum(1 for p in prompts if p.get("mode") == "coding")
    checks.append(
        {
            "check": "dataset_size_and_balance",
            "passed": 20 <= len(prompts) <= 30 and gen_count >= 10 and code_count >= 10,
            "total": len(prompts),
            "general": gen_count,
            "coding": code_count,
        }
    )

    # 2. All dataset prompts pass input validation
    all_valid = True
    for p in prompts:
        try:
            validate_input_draft(p["draft"], max_input_chars=max_input_chars)
        except ValidationError:
            all_valid = False
            break
    checks.append({"check": "all_dataset_prompts_valid", "passed": all_valid})

    # 3. Empty input rejected
    empty_rejected = False
    try:
        validate_input_draft("   \n\t  ", max_input_chars=max_input_chars)
    except ValidationError:
        empty_rejected = True
    checks.append({"check": "empty_input_rejected", "passed": empty_rejected})

    # 4. Oversized input (>8,000 chars) rejected
    oversized_rejected = False
    try:
        validate_input_draft("a" * (max_input_chars + 1), max_input_chars=max_input_chars)
    except ValidationError:
        oversized_rejected = True
    checks.append({"check": "oversized_input_rejected", "passed": oversized_rejected})

    # 5. Empty & oversized outputs rejected
    empty_out_rejected = False
    try:
        validate_output_text("", max_output_chars=max_output_chars)
    except ValidationError:
        empty_out_rejected = True
    oversized_out_rejected = False
    try:
        validate_output_text("x" * (max_output_chars + 1), max_output_chars=max_output_chars)
    except ValidationError:
        oversized_out_rejected = True
    checks.append(
        {
            "check": "output_bounds_enforced",
            "passed": empty_out_rejected and oversized_out_rejected,
        }
    )

    # 6. Coding structure validator sanity check
    sample_good = "**Goal**\nFix bug\n**Context**\nWindows\n**Constraints**\nNo deps\n**Acceptance Criteria**\nTests pass"
    sample_bad = "Just fix the bug please."
    checks.append(
        {
            "check": "coding_structure_checker",
            "passed": check_coding_structure(sample_good) and not check_coding_structure(sample_bad),
        }
    )

    return {"all_passed": all(bool(c["passed"]) for c in checks), "checks": checks}


def write_benchmark_report(
    model: str,
    thinking_level: str,
    evaluations: List[PromptEvaluation],
    report_path: Path,
) -> None:
    """Write sanitized Phase 0 benchmark metrics report to Markdown."""
    report_path.parent.mkdir(parents=True, exist_ok=True)
    ok_rows = [e for e in evaluations if e.status == "ok"]
    latencies = [e.latency_ms for e in ok_rows]
    total_cost = sum(e.estimated_cost_usd for e in ok_rows)
    coding_rows = [e for e in ok_rows if e.mode == "coding"]
    coding_pass = sum(1 for e in coding_rows if e.coding_structure_ok)
    short_rows = [e for e in ok_rows if e.short_prompt_concise_ok is not None]
    short_pass = sum(1 for e in short_rows if e.short_prompt_concise_ok)

    p50 = statistics.median(latencies) if latencies else 0.0
    p95 = (
        sorted(latencies)[min(len(latencies) - 1, int(len(latencies) * 0.95))]
        if latencies
        else 0.0
    )

    lines = [
        "# Phase 0 Gemini Flash Prompt Benchmark Report",
        "",
        f"- **Model:** `{model}` (thinking: `{thinking_level}`)",
        f"- **Completed / Total:** {len(ok_rows)} / {len(evaluations)}",
        f"- **Failure Rate:** {((len(evaluations) - len(ok_rows)) / max(1, len(evaluations))) * 100:.1f}%",
        f"- **Latency (p50 / p95):** {p50:.0f} ms / {p95:.0f} ms",
        f"- **Estimated Total Cost:** USD {total_cost:.6f} (avg USD {(total_cost / max(1, len(ok_rows))):.6f}/prompt)",
        f"- **Coding 4-Section Compliance:** {coding_pass} / {len(coding_rows)}",
        f"- **Short-Prompt Conciseness Pass:** {short_pass} / {len(short_rows)}",
        "",
        "| ID | Mode | Category | In Chars | Out Chars | Bloat | Latency (ms) | In/Out Tok | Est. Cost (USD) | Coding Struct | Status |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for e in evaluations:
        struct_str = "n/a" if e.coding_structure_ok is None else ("PASS" if e.coding_structure_ok else "FAIL")
        clean_err = e.error.replace("\n", " ").replace("|", "/")
        status_str = e.status if not clean_err else f"{e.status}: {clean_err[:90]}"
        lines.append(
            f"| {e.id} | {e.mode} | {e.category} | {e.input_chars} | {e.output_chars} "
            f"| {e.bloat_ratio:.2f}x | {e.latency_ms:.0f} | {e.prompt_tokens}/{e.output_tokens} "
            f"| {e.estimated_cost_usd:.6f} | {struct_str} | {status_str} |"
        )
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_live_benchmark(
    dataset_path: Path,
    model: str,
    thinking_level: str,
    timeout_seconds: float,
    max_input_chars: int,
    max_output_chars: int,
    input_usd_per_1m: float,
    output_usd_per_1m: float,
    report_path: Path,
    limit: Optional[int],
    accept_privacy: bool,
) -> int:
    api_key = get_api_key()
    if not api_key:
        print(
            "Error: No Gemini API key found in Windows Credential Manager.\n"
            "Run: .venv\\Scripts\\python.exe -m spikes.credential_setup set"
        )
        return 1

    if not accept_privacy:
        print(PRIVACY_DISCLOSURE)
        answer = input("\nProceed with sending benchmark prompts to Gemini API? [y/N]: ").strip().lower()
        if answer not in ("y", "yes"):
            print("Aborted.")
            return 1

    data = json.loads(dataset_path.read_text(encoding="utf-8"))
    prompts = data.get("prompts", [])
    if limit is not None:
        prompts = prompts[:limit]

    client = build_client(api_key, timeout_seconds=timeout_seconds)
    evaluations: List[PromptEvaluation] = []

    for idx, item in enumerate(prompts, start=1):
        pid = item["id"]
        mode = item["mode"]
        category = item.get("category", "")
        draft = item["draft"]
        max_bloat = item.get("max_expected_bloat_ratio")
        print(f"[{idx}/{len(prompts)}] Running {pid} ({mode}/{category})...", end=" ", flush=True)
        try:
            refined, in_tok, out_tok, latency_ms = enhance_prompt(
                client=client,
                draft=draft,
                mode=mode,
                model=model,
                max_input_chars=max_input_chars,
                max_output_chars=max_output_chars,
                thinking_level=thinking_level,
            )
            bloat = len(refined) / max(1, len(draft))
            cost = (in_tok / 1_000_000.0) * input_usd_per_1m + (
                out_tok / 1_000_000.0
            ) * output_usd_per_1m
            coding_ok = check_coding_structure(refined) if mode == "coding" else None
            short_ok = (bloat <= float(max_bloat)) if max_bloat is not None else None
            evaluations.append(
                PromptEvaluation(
                    id=pid,
                    mode=mode,
                    category=category,
                    input_chars=len(draft),
                    output_chars=len(refined),
                    bloat_ratio=bloat,
                    latency_ms=latency_ms,
                    prompt_tokens=in_tok,
                    output_tokens=out_tok,
                    estimated_cost_usd=cost,
                    coding_structure_ok=coding_ok,
                    short_prompt_concise_ok=short_ok,
                    status="ok",
                )
            )
            print(f"OK ({latency_ms:.0f} ms, {len(refined)} chars, {bloat:.1f}x)")
        except genai_errors.APIError as exc:
            evaluations.append(
                PromptEvaluation(
                    id=pid,
                    mode=mode,
                    category=category,
                    input_chars=len(draft),
                    output_chars=0,
                    bloat_ratio=0.0,
                    latency_ms=0.0,
                    prompt_tokens=0,
                    output_tokens=0,
                    estimated_cost_usd=0.0,
                    coding_structure_ok=False if mode == "coding" else None,
                    short_prompt_concise_ok=False if max_bloat is not None else None,
                    status="api_error",
                    error=f"HTTP {getattr(exc, 'code', '?')}: {exc}",
                )
            )
            print(f"API_ERROR ({exc})")
        except Exception as exc:
            evaluations.append(
                PromptEvaluation(
                    id=pid,
                    mode=mode,
                    category=category,
                    input_chars=len(draft),
                    output_chars=0,
                    bloat_ratio=0.0,
                    latency_ms=0.0,
                    prompt_tokens=0,
                    output_tokens=0,
                    estimated_cost_usd=0.0,
                    coding_structure_ok=False if mode == "coding" else None,
                    short_prompt_concise_ok=False if max_bloat is not None else None,
                    status="error",
                    error=str(exc),
                )
            )
            print(f"ERROR ({exc})")

    write_benchmark_report(model, thinking_level, evaluations, report_path)
    print(f"\nWrote benchmark report to {report_path}")
    failures = [e for e in evaluations if e.status != "ok"]
    return 0 if not failures else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Phase 0 Spike 3: Gemini Flash Prompt Quality, Latency, and Cost Benchmark"
    )
    parser.add_argument("--dry-run", action="store_true", help="Run offline guardrail & dataset checks.")
    parser.add_argument(
        "--list-models",
        action="store_true",
        help="List available Gemini Flash models for your stored API key.",
    )
    parser.add_argument("--model", type=str, default=DEFAULT_MODEL, help=f"Gemini model ID (default: {DEFAULT_MODEL}).")
    parser.add_argument(
        "--thinking-level",
        choices=("minimal", "low", "medium", "high", "default"),
        default=DEFAULT_THINKING_LEVEL,
        help=f"Thinking level for latency control (default: {DEFAULT_THINKING_LEVEL}).",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS, help="Request timeout in seconds.")
    parser.add_argument("--max-input-chars", type=int, default=DEFAULT_MAX_INPUT_CHARS)
    parser.add_argument("--max-output-chars", type=int, default=DEFAULT_MAX_OUTPUT_CHARS)
    parser.add_argument("--input-usd-per-1m", type=float, default=DEFAULT_INPUT_USD_PER_1M)
    parser.add_argument("--output-usd-per-1m", type=float, default=DEFAULT_OUTPUT_USD_PER_1M)
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path("spikes/benchmark_dataset.json"),
        help="Path to benchmark dataset JSON.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path("reports/phase0_benchmark_report.md"),
        help="Path to write Markdown benchmark report.",
    )
    parser.add_argument("--limit", type=int, default=None, help="Run only the first N prompts (optional smoke run).")
    parser.add_argument(
        "--accept-privacy",
        action="store_true",
        help="Non-interactively acknowledge external Gemini API transmission.",
    )
    args = parser.parse_args(argv)

    if args.dry_run:
        res = run_guardrail_dry_checks(
            args.dataset,
            max_input_chars=args.max_input_chars,
            max_output_chars=args.max_output_chars,
        )
        print(json.dumps(res, indent=2))
        return 0 if res["all_passed"] else 1

    if args.list_models:
        api_key = get_api_key()
        if not api_key:
            print("Error: No Gemini API key stored in Windows Credential Manager.")
            return 1
        models = list_flash_models(api_key)
        print(json.dumps(models, indent=2))
        return 0

    return run_live_benchmark(
        dataset_path=args.dataset,
        model=args.model,
        thinking_level=args.thinking_level,
        timeout_seconds=args.timeout,
        max_input_chars=args.max_input_chars,
        max_output_chars=args.max_output_chars,
        input_usd_per_1m=args.input_usd_per_1m,
        output_usd_per_1m=args.output_usd_per_1m,
        report_path=args.report,
        limit=args.limit,
        accept_privacy=args.accept_privacy,
    )


if __name__ == "__main__":
    raise SystemExit(main())
