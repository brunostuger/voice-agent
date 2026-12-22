"""The Google budget: how many requests one call, and the whole demo each day, may send.

Google's own daily quotas (set in the Google Cloud console) stop everything once
they're reached, for every visitor. So every request is counted in the
database before it goes out:

- Per call: one caller who keeps asking for new places can't use up the day for
  everyone else. A normal call sends about 2 to 4 Text Searches, 0 to 6 Geocodings
  and 1 to 3 routes. Its job card's map is drawn once or twice (the browser keeps it).
- Per day: our own stop comes a little before Google's, so the agent says plainly
  that today's lookups are used up instead of "the map isn't working".

The day is the date in Los Angeles, because Google's quotas start over at midnight
Pacific time.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from towdemo.database import Database
from towdemo.google import Api, BudgetSpentError

LOS_ANGELES = ZoneInfo("America/Los_Angeles")

PER_CALL: dict[Api, int] = {"text_search": 10, "geocode": 20, "routes": 10, "static_map": 10}
"""The most requests one call may send to each service in a day."""

PER_DAY: dict[Api, int] = {
    "text_search": 90,
    "geocode": 180,
    "routes": 180,
    "static_map": 180,
}
"""The most requests all calls together may send each day. Google's own quotas are 100
Text Searches, 200 Geocodings, 200 routes and 200 maps a day, so ours stops first, as long as
nothing else uses the same Google key that day (see tests/google_answers/record.py)."""

WHOLE_DAY = "all calls"
"""The name the day's total is counted under. A real call id always starts with "conv_"."""


def los_angeles_day(now: datetime | None = None) -> str:
    """Today's date in Los Angeles, like "2026-12-07"."""
    return (now or datetime.now(LOS_ANGELES)).astimezone(LOS_ANGELES).date().isoformat()


class CallBudget:
    """Counts one call's Google requests, and the day's, before each one goes out."""

    def __init__(self, database: Database, conversation_id: str) -> None:
        if not conversation_id:
            raise ValueError("A budget needs the call's id")
        self._database = database
        self._conversation_id = conversation_id

    async def spend(self, api: Api) -> None:
        # The day is read at each request, so a call that runs past midnight counts in
        # the new day, the same day Google counts it in. Its own count starts over then
        # too. A call lasts at most 5 minutes, so that hardly matters for its lookups, but
        # its maps can be asked for a day later: at most 10 on each of the two days.
        day = los_angeles_day()
        # The call first: a call over its own budget never uses up the day's.
        if not await self._database.spend_google(day, self._conversation_id, api, PER_CALL[api]):
            raise BudgetSpentError(api, whole_day=False)
        if not await self._database.spend_google(day, WHOLE_DAY, api, PER_DAY[api]):
            raise BudgetSpentError(api, whole_day=True)
