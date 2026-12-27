"""Counts and Wilson 95% confidence intervals."""

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class WilsonResult:
    successes: int
    total: int
    rate: float | None
    low: float | None
    high: float | None

    def format(self) -> str:
        if self.total == 0 or self.rate is None or self.low is None or self.high is None:
            return "0/0 (n/a)"
        return (
            f"{self.successes}/{self.total} "
            f"({self.rate * 100:.1f}%, 95% Wilson {self.low * 100:.1f}-{self.high * 100:.1f}%)"
        )


def wilson_interval(successes: int, total: int, z: float = 1.959963984540054) -> WilsonResult:
    if total < 0 or successes < 0 or successes > total:
        raise ValueError("Require 0 <= successes <= total")
    if total == 0:
        return WilsonResult(successes=0, total=0, rate=None, low=None, high=None)
    p = successes / total
    z2 = z * z
    denominator = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denominator
    half_width = (
        z
        * math.sqrt(p * (1.0 - p) / total + z2 / (4.0 * total * total))
        / denominator
    )
    return WilsonResult(
        successes=successes,
        total=total,
        rate=p,
        low=0.0 if successes == 0 else max(0.0, center - half_width),
        high=1.0 if successes == total else min(1.0, center + half_width),
    )

