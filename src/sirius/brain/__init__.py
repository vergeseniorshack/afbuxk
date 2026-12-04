# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Brain package: loop, prompts, results."""

from .loop import BrainLoop, BrainResult
from .prompts import (
    TASK_PROMPTS,
    build_prompt_cache_key,
    build_system_prompt,
    build_user_prompt,
)

__all__ = [
    "BrainLoop",
    "BrainResult",
    "TASK_PROMPTS",
    "build_prompt_cache_key",
    "build_system_prompt",
    "build_user_prompt",
]
