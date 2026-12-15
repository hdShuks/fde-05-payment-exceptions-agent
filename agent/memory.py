"""Two kinds of memory.

- Working memory: the per-case scratchpad (observations and steps) kept on the case.
- Long-term memory: resolved cases stored in SQLite, recalled for similar new breaks
  (same break type and counterparty, or same break type and corridor), so the agent
  reuses what analysts approved before.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path


class CaseMemory:
    def __init__(self, path: str | Path = ":memory:"):
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.execute("""CREATE TABLE IF NOT EXISTS resolutions (
            break_type TEXT, counterparty TEXT, corridor TEXT, action TEXT, reason_code TEXT,
            approved INTEGER, note TEXT)""")

    def remember(self, break_type: str, counterparty: str, corridor: str, action: str, reason_code: str, approved: bool, note: str) -> None:
        self.conn.execute("INSERT INTO resolutions VALUES (?,?,?,?,?,?,?)",
                          (break_type, counterparty, corridor, action, reason_code, int(approved), note))
        self.conn.commit()

    def recall(self, break_type: str, counterparty: str, corridor: str, limit: int = 3) -> list[dict]:
        rows = self.conn.execute(
            """SELECT action, reason_code, approved, note,
                      (counterparty = ?) * 2 + (corridor = ?) AS score
               FROM resolutions WHERE break_type = ? ORDER BY score DESC, rowid DESC LIMIT ?""",
            (counterparty, corridor, break_type, limit)).fetchall()
        return [{"action": a, "reason_code": r, "approved": bool(ap), "note": n, "similarity": s} for a, r, ap, n, s in rows]

    def dump(self) -> str:
        return json.dumps([dict(zip(["break_type", "counterparty", "corridor", "action", "reason_code", "approved", "note"], r))
                           for r in self.conn.execute("SELECT * FROM resolutions")], indent=2)
