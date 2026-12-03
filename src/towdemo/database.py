"""The database, behind a small interface.

The routes only talk to `Database`. On Cloudflare that's D1; in the tests it's
a fake that lives in memory, so they run without the internet.
"""

from typing import Any, Protocol


class Database(Protocol):
    """Everything the app needs from a database. It grows as the app does."""

    async def is_reachable(self) -> bool: ...


class D1Database:
    """Cloudflare D1, reached through the Worker's `DB` binding."""

    def __init__(self, binding: Any) -> None:
        self._binding = binding

    async def is_reachable(self) -> bool:
        value = await self._binding.prepare("SELECT 1 AS ok").first("ok")
        return bool(value == 1)
