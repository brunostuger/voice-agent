"""The daily clean-up: nothing the demo saves about a call stays more than 30 days.

Cloudflare runs it once a day (the "crons" setting in wrangler.jsonc, through src/entry.py):

- After a week, the route lines saved for the maps are wiped. The live board only shows the
  last day's jobs, so nobody needs them anymore.
- After 27 days, everything else goes: the jobs, prices, places, scores, phone codes and
  visitors. Google allows keeping map points for at most 30 days.
- The calls themselves turn into plain counts (the day, browser or phone, the minutes) with
  nothing left about who called or when that day, because the month's minutes are counted
  from them.

27 and not 30, because a row can go up to 3 days later than that: it waits up to a day for
the night's run, another day if that run fails, and one more when its own date isn't exact
(some rows only know their day, and a missed call's review can start a day after the call).
"""

import logging
from collections.abc import Awaitable

from towdemo.database import WHEN_MADE, Database

logger = logging.getLogger(__name__)

ROUTE_DAYS = 7
"""How many days a saved route line is kept."""
KEEP_DAYS = 27
"""How many days everything else is kept."""


class CleanUpError(Exception):
    """Part of the clean-up failed. Cloudflare then marks the night's run as failed."""


async def clean_up(database: Database) -> None:
    """Every step runs, even when one before it fails; the next day tries that one again."""
    done = [
        await _step("route lines wiped", database.forget_routes(ROUTE_DAYS)),
        await _step("calls turned into counts", database.forget_callers(KEEP_DAYS)),
    ]
    for table in WHEN_MADE:
        done.append(await _step(f"{table} deleted", database.delete_old(table, KEEP_DAYS)))
    if not all(done):
        raise CleanUpError


async def _step(what: str, job: Awaitable[int]) -> bool:
    """Runs one step and logs how many rows it changed. False when it failed."""
    try:
        logger.info("Daily clean-up: %s old %s", await job, what)
    except Exception:
        logger.exception("Daily clean-up: this step failed: old %s", what)
        return False
    return True
