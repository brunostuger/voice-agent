"""Cloudflare's Rate Limiting binding: how many requests one visitor sent in the last minute.

This file only works on Cloudflare (it needs the `js` module, which only exists there).
The routes talk to `RateLimit` in app.py instead, so the tests can hand them a fake.
Cloudflare counts in each of its locations separately and only roughly, so this is a
brake on floods, not an exact count: the exact daily limits are in the database.
"""

from typing import Any

from pyodide.ffi import to_js


class WorkersRateLimit:
    """One rate limiting rule from wrangler.jsonc (its "ratelimits" list)."""

    def __init__(self, binding: Any) -> None:
        self._binding = binding

    async def allow(self, key: str) -> bool:
        """Counts one request for `key`. False once `key` went over the rule's limit."""
        from js import Object  # type: ignore[import-not-found]

        # Cloudflare wants a JavaScript object like { key: "..." }, not a Python dict.
        options = to_js({"key": key}, dict_converter=Object.fromEntries)
        outcome = await self._binding.limit(options)
        return bool(outcome.success)
