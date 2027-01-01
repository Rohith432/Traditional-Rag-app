"""Bootstrap 95% intervals over questions. Seeded, so the same scores give the same interval."""
from __future__ import annotations

import random
import statistics as st
from functools import cache

RESAMPLES = 2000


@cache
def _draws(n: int) -> list[list[int]]:
    rng = random.Random(0)
    return [rng.choices(range(n), k=n) for _ in range(RESAMPLES)]


def interval(values: list[float]) -> dict[str, float]:
    """Mean with a percentile interval. Give per-question differences to get a paired comparison."""
    means = sorted(sum(values[i] for i in draw) / len(values) for draw in _draws(len(values)))
    return {"mean": round(st.mean(values), 4), "low": round(means[int(0.025 * RESAMPLES)], 4),
            "high": round(means[int(0.975 * RESAMPLES) - 1], 4)}


def percentile(values: list[float], share: float) -> float:
    return sorted(values)[min(len(values) - 1, int(share * len(values)))]
