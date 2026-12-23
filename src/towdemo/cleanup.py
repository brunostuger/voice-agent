"""The daily clean-up: nothing the demo saves about a call stays more than 30 days, and the
job itself goes after about 2.

Cloudflare runs it once a day (the "crons" setting in wrangler.jsonc, through src/entry.py):

- After 2 days, the jobs, prices and looked-up places go, with the route lines and the
  customer's name in them. The live board only shows the last day's calls, so nobody needs
  them anymore, and Google's rules limit how long its map data may be kept.
- After 27 days, everything else goes: the scores (their reasons can quote a line from the
  call, with a name or an address in it), phone codes, visitors and counters.
- The calls themselves turn into plain counts (the day, browser or phone, the minutes) with
  nothing left about who called or when that day, because the month's minutes are counted
  from them.

27 and not 30, because a row can go up to 3 days later than that: it waits up to a day for
the night's run, another day if that run fails, and one more when its own date isn't exact
(some rows only know their day, and a missed call's review can start a day after the call).
"""

import logging
from collections.abc import Awaitable

from towdemo.database import WHEN_MADE, Database, OldTable

logger = logging.getLogger(__name__)

JOB_TABLES: tuple[OldTable, ...] = ("quotes", "jobs", "found_places")
"""What a call saved about the job, all of it built on Google's answers."""
JOB_DAYS = 2
"""How many days those are kept."""
KEEP_DAYS = 27
"""How many days everything else is kept."""


class CleanUpError(Exception):
    """Part of the clean-up failed. Cloudflare then marks the night's run as failed."""


async def clean_up(database: Database) -> None:
    """Every step runs, even when one before it fails; the next day tries that one again."""
    done = [await _step("calls turned into counts", database.forget_callers(KEEP_DAYS))]
    for table in WHEN_MADE:
        days = JOB_DAYS if table in JOB_TABLES else KEEP_DAYS
        done.append(await _step(f"{table} deleted", database.delete_old(table, days)))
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
