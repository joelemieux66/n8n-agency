"""Budget enforcement helpers for the execution contract."""

from __future__ import annotations

import asyncio
from typing import Any, Coroutine, TypeVar

T = TypeVar("T")


class BudgetWallClockExceeded(Exception):
    """Raised by wall_clock_guard when the wall-clock budget is exhausted."""

    def __init__(self, seconds: int) -> None:
        self.seconds = seconds
        super().__init__(f"Wall-clock budget exceeded: {seconds}s")


def build_usage_limits(contract: Any) -> Any:
    """Return a pydantic_ai UsageLimits configured from the contract.

    Raises ImportError if pydantic_ai.usage is not available.
    """
    from pydantic_ai.usage import UsageLimits  # type: ignore[import]

    return UsageLimits(
        total_tokens_limit=contract.max_tokens,
        request_limit=contract.max_tool_calls,
    )


async def wall_clock_guard(contract: Any, coro: Coroutine[Any, Any, T]) -> T:
    """Wrap *coro* in asyncio.wait_for using contract.max_wall_clock_seconds.

    On timeout, raises BudgetWallClockExceeded (never raw TimeoutError).
    """
    try:
        return await asyncio.wait_for(coro, timeout=contract.max_wall_clock_seconds)
    except (asyncio.TimeoutError, TimeoutError) as exc:
        raise BudgetWallClockExceeded(contract.max_wall_clock_seconds) from exc
