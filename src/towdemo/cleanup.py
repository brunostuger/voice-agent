"""The daily clean-up: it wipes the route lines saved for the maps.

Cloudflare runs it once a day (the "crons" setting in wrangler.jsonc, through src/entry.py).

Google allows keeping a route's points for at most 30 days, and the live board only shows
the last day's jobs, so a week is plenty. If a clean-up ever fails, the next day's does the
same work, long before the 30 days are up.
"""

import logging

from towdemo.database import Database

logger = logging.getLogger(__name__)

ROUTE_DAYS = 7
"""How many days a saved route line is kept."""


async def clean_up(database: Database) -> None:
    wiped = await database.forget_routes(ROUTE_DAYS)
    logger.info("Daily clean-up: wiped %s old route lines", wiped)
