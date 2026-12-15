"""Append-only trade journal (JSON lines) used for budgets, settlement and performance reports."""
import json
from datetime import datetime, timezone
from pathlib import Path

UTC = timezone.utc


class Journal:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()] if path.exists() else []

    def add(self, row: dict) -> None:
        self.rows.append(row)
        self.save()

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in self.rows))
        tmp.replace(self.path)

    def mode_rows(self, mode: str):
        return [r for r in self.rows if r["mode"] == mode]

    def spent(self, mode: str, since: datetime, event: str | None = None) -> float:
        return round(sum(r["cost"] for r in self.mode_rows(mode)
                         if datetime.fromisoformat(r["ts"]) >= since and (event is None or r["event"] == event)), 2)

    def open_tickers(self, mode: str) -> set:
        return {r["ticker"] for r in self.mode_rows(mode) if r.get("status") == "open"}


def month_start(now: datetime) -> datetime:
    return datetime(now.year, now.month, 1, tzinfo=UTC)


def day_start(now: datetime) -> datetime:
    return datetime(now.year, now.month, now.day, tzinfo=UTC)
