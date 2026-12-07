"""A stand-in for Cloudflare's D1 database in the tests, built on Python's own SQLite.

D1 is SQLite run by Cloudflare, so the app's real SQL runs here unchanged, on the
tables made by migrations/. Only the few D1 calls the app uses are copied:
prepare(), bind(), all() and run().
"""

import asyncio
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


class SqliteD1:
    """Behaves like the Worker's `DB` binding, in memory."""

    def __init__(self) -> None:
        # The test client runs the app in a second thread, on the same database.
        self.connection = sqlite3.connect(":memory:", check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        for migration in sorted(MIGRATIONS.glob("*.sql")):
            self.connection.executescript(migration.read_text())

    def prepare(self, sql: str) -> Statement:
        return Statement(self.connection, sql, ())


class Statement:
    def __init__(self, connection: sqlite3.Connection, sql: str, values: tuple[Any, ...]) -> None:
        self._connection = connection
        self._sql = sql
        self._values = values

    def bind(self, *values: Any) -> Statement:
        # Like D1, refuse Python's None: on Cloudflare it would arrive as "undefined".
        assert None not in values, "D1 can't bind None; write NULL in the SQL instead"
        return Statement(self._connection, self._sql, values)

    async def all(self) -> SimpleNamespace:
        await asyncio.sleep(0)  # Lets other requests run in between, as a real database would.
        rows = self._connection.execute(self._sql, self._values).fetchall()
        # D1 saves every statement at once, including an UPDATE ... RETURNING read with all().
        self._connection.commit()
        return SimpleNamespace(results=[dict(row) for row in rows])

    async def run(self) -> SimpleNamespace:
        await asyncio.sleep(0)
        cursor = self._connection.execute(self._sql, self._values)
        self._connection.commit()
        return SimpleNamespace(meta=SimpleNamespace(changes=cursor.rowcount))
