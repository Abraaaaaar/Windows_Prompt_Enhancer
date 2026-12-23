"""Volatile in-memory session metrics tracker (zero prompt text, zero disk persistence)."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Dict

# Conservative default Flash token pricing estimates (USD per 1M tokens)
DEFAULT_INPUT_USD_PER_1M = 0.15
DEFAULT_OUTPUT_USD_PER_1M = 0.60


@dataclass
class SessionStatsSnapshot:
    total_requests: int
    succeeded: int
    aborted_to_fallback: int
    failed: int
    undo_restored: int
    avg_latency_ms: float
    last_latency_ms: float
    total_prompt_tokens: int
    total_output_tokens: int
    estimated_cost_usd: float


class SessionStats:
    """Thread-safe in-memory telemetry for the desktop dashboard."""

    def __init__(
        self,
        input_usd_per_1m: float = DEFAULT_INPUT_USD_PER_1M,
        output_usd_per_1m: float = DEFAULT_OUTPUT_USD_PER_1M,
    ) -> None:
        self.input_usd_per_1m = input_usd_per_1m
        self.output_usd_per_1m = output_usd_per_1m
        self._lock = threading.Lock()
        self._total_requests = 0
        self._succeeded = 0
        self._aborted_to_fallback = 0
        self._failed = 0
        self._undo_restored = 0
        self._total_latency_ms = 0.0
        self._last_latency_ms = 0.0
        self._total_prompt_tokens = 0
        self._total_output_tokens = 0

    def record_success(
        self,
        latency_ms: float,
        prompt_tokens: int = 0,
        output_tokens: int = 0,
        fallback: bool = False,
    ) -> None:
        with self._lock:
            self._total_requests += 1
            if fallback:
                self._aborted_to_fallback += 1
            else:
                self._succeeded += 1
            self._total_latency_ms += max(0.0, latency_ms)
            self._last_latency_ms = max(0.0, latency_ms)
            self._total_prompt_tokens += max(0, prompt_tokens)
            self._total_output_tokens += max(0, output_tokens)

    def record_failure(self) -> None:
        with self._lock:
            self._total_requests += 1
            self._failed += 1

    def record_undo(self) -> None:
        with self._lock:
            self._undo_restored += 1

    def reset(self) -> None:
        with self._lock:
            self._total_requests = 0
            self._succeeded = 0
            self._aborted_to_fallback = 0
            self._failed = 0
            self._undo_restored = 0
            self._total_latency_ms = 0.0
            self._last_latency_ms = 0.0
            self._total_prompt_tokens = 0
            self._total_output_tokens = 0

    def snapshot(self) -> SessionStatsSnapshot:
        with self._lock:
            completed = self._succeeded + self._aborted_to_fallback
            avg_ms = (self._total_latency_ms / completed) if completed > 0 else 0.0
            cost = (self._total_prompt_tokens / 1_000_000.0) * self.input_usd_per_1m + (
                self._total_output_tokens / 1_000_000.0
            ) * self.output_usd_per_1m
            return SessionStatsSnapshot(
                total_requests=self._total_requests,
                succeeded=self._succeeded,
                aborted_to_fallback=self._aborted_to_fallback,
                failed=self._failed,
                undo_restored=self._undo_restored,
                avg_latency_ms=avg_ms,
                last_latency_ms=self._last_latency_ms,
                total_prompt_tokens=self._total_prompt_tokens,
                total_output_tokens=self._total_output_tokens,
                estimated_cost_usd=cost,
            )

    def to_dict(self) -> Dict[str, float | int]:
        s = self.snapshot()
        return {
            "total_requests": s.total_requests,
            "succeeded": s.succeeded,
            "aborted_to_fallback": s.aborted_to_fallback,
            "failed": s.failed,
            "undo_restored": s.undo_restored,
            "avg_latency_ms": round(s.avg_latency_ms, 1),
            "last_latency_ms": round(s.last_latency_ms, 1),
            "total_prompt_tokens": s.total_prompt_tokens,
            "total_output_tokens": s.total_output_tokens,
            "estimated_cost_usd": round(s.estimated_cost_usd, 6),
        }
