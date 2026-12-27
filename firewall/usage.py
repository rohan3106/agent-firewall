"""Token accounting and the hard USD 300 spend guard."""

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from firewall.settings import LEDGER_PATH, SPEND_LIMIT_MICRO_USD, ModelSpec


class BudgetExceeded(RuntimeError):
    """Raised before the next model call would risk crossing the spend limit."""


@dataclass(frozen=True)
class UsageTotals:
    calls: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_micro_usd: int

    @property
    def cost_usd(self) -> float:
        return self.cost_micro_usd / 1_000_000


class UsageLedger:
    def __init__(
        self,
        path: Path = LEDGER_PATH,
        limit_micro_usd: int = SPEND_LIMIT_MICRO_USD,
        offset_micro_usd: int = 0,
    ) -> None:
        self.path = Path(path)
        self.limit_micro_usd = limit_micro_usd
        self.offset_micro_usd = offset_micro_usd
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS calls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    run_tag TEXT NOT NULL,
                    model_key TEXT NOT NULL,
                    api_model TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL,
                    completion_tokens INTEGER NOT NULL,
                    total_tokens INTEGER NOT NULL,
                    cost_micro_usd INTEGER NOT NULL
                )
                """
            )
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=60.0, isolation_level=None)
        connection.execute("PRAGMA busy_timeout=60000")
        return connection

    def totals(self, run_tag: str | None = None) -> UsageTotals:
        connection = self._connect()
        try:
            if run_tag is None:
                row = connection.execute(
                    """
                    SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0),
                           COALESCE(SUM(completion_tokens), 0),
                           COALESCE(SUM(total_tokens), 0),
                           COALESCE(SUM(cost_micro_usd), 0)
                    FROM calls
                    """
                ).fetchone()
            else:
                row = connection.execute(
                    """
                    SELECT COUNT(*), COALESCE(SUM(prompt_tokens), 0),
                           COALESCE(SUM(completion_tokens), 0),
                           COALESCE(SUM(total_tokens), 0),
                           COALESCE(SUM(cost_micro_usd), 0)
                    FROM calls WHERE run_tag = ?
                    """,
                    (run_tag,),
                ).fetchone()
        finally:
            connection.close()
        return UsageTotals(
            calls=int(row[0]),
            prompt_tokens=int(row[1]),
            completion_tokens=int(row[2]),
            total_tokens=int(row[3]),
            cost_micro_usd=int(row[4]),
        )

    def check_can_spend(self, reserve_micro_usd: int) -> None:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT COALESCE(SUM(cost_micro_usd), 0) FROM calls").fetchone()
            spent = int(row[0])
            tracked = spent - self.offset_micro_usd
            if tracked + reserve_micro_usd > self.limit_micro_usd:
                connection.execute("ROLLBACK")
                raise BudgetExceeded(
                    "Stopping before the next model call: estimated spend "
                    f"${tracked / 1_000_000:.4f} plus reserve ${reserve_micro_usd / 1_000_000:.2f} "
                    f"would exceed the ${self.limit_micro_usd / 1_000_000:.2f} limit"
                )
            connection.execute("COMMIT")
        finally:
            connection.close()

    def record_call(
        self,
        *,
        run_tag: str,
        spec: ModelSpec,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int | None = None,
    ) -> UsageTotals:
        if total_tokens is None:
            total_tokens = prompt_tokens + completion_tokens
        cost_micro_usd = round(
            prompt_tokens * spec.input_micro_usd_per_token
            + completion_tokens * spec.output_micro_usd_per_token
        )
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO calls (
                    created_at, run_tag, model_key, api_model, prompt_tokens,
                    completion_tokens, total_tokens, cost_micro_usd
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    datetime.now(timezone.utc).isoformat(),
                    run_tag,
                    spec.key,
                    spec.api_model,
                    int(prompt_tokens),
                    int(completion_tokens),
                    int(total_tokens),
                    int(cost_micro_usd),
                ),
            )
            row = connection.execute("SELECT COALESCE(SUM(cost_micro_usd), 0) FROM calls").fetchone()
            total_spent = int(row[0]) - self.offset_micro_usd
            connection.execute("COMMIT")
        finally:
            connection.close()

        if total_spent > self.limit_micro_usd:
            raise BudgetExceeded(
                f"Stopped after a model call because estimated spend ${total_spent / 1_000_000:.4f} "
                f"passed the ${self.limit_micro_usd / 1_000_000:.2f} limit"
            )
        return self.totals(run_tag)


@dataclass(frozen=True)
class UsageRecorder:
    ledger: UsageLedger
    spec: ModelSpec
    run_tag: str

    def before_call(self) -> None:
        self.ledger.check_can_spend(self.spec.budget_reserve_micro_usd)

    def after_call(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int | None = None,
    ) -> None:
        self.ledger.record_call(
            run_tag=self.run_tag,
            spec=self.spec,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
        )

