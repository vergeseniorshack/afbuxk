# free signals: https://194-242-56-10.sslip.io/m/gh
"""Daily LLM spend budget (estimates, fail-safe).

Prices are rough per-1M-token (input, output) estimates used only to trip
the daily breaker; unknown models fall back to the default rate.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

# (input_usd_per_1m, output_usd_per_1m) — estimates, not billing truth.
MODEL_PRICES: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "deepseek-chat": (0.27, 1.10),
}
DEFAULT_PRICE = MODEL_PRICES["gpt-4o-mini"]


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Estimate call cost in USD (cached input billed at full input rate)."""
    rate_in, rate_out = MODEL_PRICES.get(model.strip(), DEFAULT_PRICE)
    prompt_cost = prompt_tokens / 1_000_000 * rate_in
    completion_cost = completion_tokens / 1_000_000 * rate_out
    return prompt_cost + completion_cost


class BudgetCounter:
    """Tracks spend for the current UTC day; rolls over at midnight."""

    def __init__(
        self,
        daily_budget_usd: float,
        *,
        today: Callable[[], date] | None = None,
    ) -> None:
        if daily_budget_usd <= 0:
            raise ValueError("daily_budget_usd must be greater than zero")
        self._budget = daily_budget_usd
        self._today = today or date.today
        self._day = self._today()
        self._spent = 0.0

    @property
    def spent_usd(self) -> float:
        self._rollover()
        return self._spent

    @property
    def exhausted(self) -> bool:
        return self.spent_usd >= self._budget

    def add(self, cost_usd: float) -> float:
        """Record spend; returns the new day total."""
        if cost_usd < 0:
            raise ValueError("cost_usd cannot be negative")
        self._rollover()
        self._spent += cost_usd
        return self._spent

    def _rollover(self) -> None:
        today = self._today()
        if today != self._day:
            self._day = today
            self._spent = 0.0
