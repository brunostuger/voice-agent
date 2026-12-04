"""The database, behind a small interface.

The routes only talk to `Database`. On Cloudflare that's D1 (SQLite run by
Cloudflare); the tests run the very same SQL on Python's own SQLite, in memory.
The tables are made by the files in migrations/.
"""

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class SavedQuote:
    """The last price get_quote gave for one job in one call."""

    details: str
    """What get_quote was asked, as JSON, so a what-if price can fill in the rest."""
    price_cents: int
    discount_cents: int | None
    """How much the discount took off, or None if it wasn't given."""


class Database(Protocol):
    """Everything the app needs from a database. It grows as the app does."""

    async def is_reachable(self) -> bool: ...

    async def last_quote(self, conversation_id: str, job: int) -> SavedQuote | None: ...

    async def discount_given(self, conversation_id: str) -> bool:
        """True once the caller got the discount in this call, on any job."""
        ...

    async def save_quote(
        self,
        conversation_id: str,
        job: int,
        details: str,
        price_cents: int,
        discount_if_given: int,
    ) -> int | None:
        """Keeps this job's newest price, replacing the one before.

        If the call already got its discount (on any job), the new price keeps it:
        `discount_if_given` is saved with it and returned. Otherwise it returns None.
        The check and the write are one SQL statement, so a discount given a moment
        earlier is never wiped out by a new price.
        """
        ...

    async def give_discount(
        self, conversation_id: str, job: int, price_cents: int, discount_cents: int
    ) -> bool:
        """Marks the discount as given on the price it was worked out from. False if this
        call already had it, or if that job's price changed in the meantime.

        One SQL statement checks and writes at the same time, so even two requests
        arriving together can't both get the discount.
        """
        ...


class D1Database:
    """Cloudflare D1, reached through the Worker's `DB` binding."""

    def __init__(self, binding: Any) -> None:
        self._binding = binding

    async def is_reachable(self) -> bool:
        rows = await self._rows("SELECT 1 AS ok")
        return bool(rows and rows[0]["ok"] == 1)

    async def last_quote(self, conversation_id: str, job: int) -> SavedQuote | None:
        rows = await self._rows(
            "SELECT details, price_cents, discount_cents FROM quotes"
            " WHERE conversation_id = ? AND job = ?",
            conversation_id,
            job,
        )
        if not rows:
            return None
        row = rows[0]
        return SavedQuote(row["details"], int(row["price_cents"]), row["discount_cents"])

    async def discount_given(self, conversation_id: str) -> bool:
        rows = await self._rows(
            "SELECT 1 AS given FROM quotes"
            " WHERE conversation_id = ? AND discount_cents IS NOT NULL LIMIT 1",
            conversation_id,
        )
        return bool(rows)

    async def save_quote(
        self,
        conversation_id: str,
        job: int,
        details: str,
        price_cents: int,
        discount_if_given: int,
    ) -> int | None:
        # The new values are worked out before the old row is replaced, so EXISTS still
        # sees a discount given on this very job. NULL is written in the SQL itself:
        # Cloudflare can't receive Python's None (D1 refuses JavaScript's "undefined").
        await self._run(
            "INSERT OR REPLACE INTO quotes"
            " (conversation_id, job, details, price_cents, discount_cents)"
            " VALUES (?, ?, ?, ?, CASE WHEN EXISTS (SELECT 1 FROM quotes"
            "   WHERE conversation_id = ? AND discount_cents IS NOT NULL) THEN ? ELSE NULL END)",
            conversation_id,
            job,
            details,
            price_cents,
            conversation_id,
            discount_if_given,
        )
        # The statement saved either the discount it was given or nothing at all.
        saved = await self.last_quote(conversation_id, job)
        return discount_if_given if saved and saved.discount_cents is not None else None

    async def give_discount(
        self, conversation_id: str, job: int, price_cents: int, discount_cents: int
    ) -> bool:
        changed = await self._run(
            "UPDATE quotes SET discount_cents = ?"
            " WHERE conversation_id = ? AND job = ? AND price_cents = ?"
            " AND discount_cents IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM quotes"
            "   WHERE conversation_id = ? AND discount_cents IS NOT NULL)",
            discount_cents,
            conversation_id,
            job,
            price_cents,
            conversation_id,
        )
        return changed == 1

    async def _rows(self, sql: str, *values: Any) -> list[dict[str, Any]]:
        statement = self._binding.prepare(sql)
        if values:
            statement = statement.bind(*values)
        result = await statement.all()
        return [_to_python(row) for row in result.results]

    async def _run(self, sql: str, *values: Any) -> int:
        """Runs a statement that changes rows, and says how many it changed."""
        result = await self._binding.prepare(sql).bind(*values).run()
        return int(result.meta.changes)


def _to_python(value: Any) -> Any:
    """On Cloudflare, rows arrive as JavaScript objects; `to_py()` turns them into dicts."""
    return value.to_py() if hasattr(value, "to_py") else value
