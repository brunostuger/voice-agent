"""The database, behind a small interface.

The routes only talk to `Database`. On Cloudflare that's D1 (SQLite run by
Cloudflare); the tests run the very same SQL on Python's own SQLite, in memory.
The tables are made by the files in migrations/.
"""

from dataclasses import dataclass
from typing import Any, Literal, Protocol


@dataclass(frozen=True)
class SavedQuote:
    """The last price get_quote gave for one job in one call."""

    details: str
    """What get_quote was asked, as JSON, so a what-if price can fill in the rest."""
    price_cents: int
    discount_cents: int | None
    """How much the discount took off, or None if it wasn't given."""


@dataclass(frozen=True)
class SavedJob:
    """One job save_call_details saved: a booking, a price the caller kept, or a call-back."""

    status: str
    details: str
    """Everything the agent saved for this job, as JSON, every save merged in."""
    saves: int
    """How many times it was saved. A new save must name this number (see `save_job`)."""
    priced_trip: str | None
    """What get_quote priced for it, as JSON (the places, the vehicle), or None."""
    seconds_since_save: int
    """How long ago it was last saved, in whole seconds."""


@dataclass(frozen=True)
class FoundSpot:
    """A place find_place gave the agent in a call: its map point, and whether it's in the
    area where pickups must be (Los Angeles County)."""

    lat: float
    lng: float
    in_area: bool


MOST_SPOTS = 20
"""The most places one find_place answer can remember at once (it gives at most a few).
D1 takes at most 100 values per statement, and each place needs 4."""


type PriceUpdate = Literal["from_quote", "none", "keep"]
"""What a save does with the job's price: copy it (with the discount and what was priced)
from get_quote's saved quote, clear it, or keep what the job has."""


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

    async def get_job(self, conversation_id: str, job: int) -> SavedJob | None: ...

    async def save_job(
        self,
        conversation_id: str,
        job: int,
        seen_saves: int,
        status: str,
        details: str,
        price: PriceUpdate,
    ) -> bool:
        """Saves the job. The price, the discount and what was priced only ever come from
        this job's saved quote (never a number from the agent), as `price` says.

        `seen_saves` is the `saves` number read just before (0 for a new job). The write
        only happens if nobody saved this job in between, in the same single statement;
        otherwise it changes nothing and returns False, and the caller reads it again.
        So two saves arriving together can never wipe out each other's details, and the
        same job is always one row.
        """
        ...

    async def spend_google(self, day: str, scope: str, api: str, limit: int) -> bool:
        """Counts one request to a Google service, if `scope` (a call, or the whole day) has
        sent fewer than `limit` on `day`. False, with nothing counted, when it has.

        The check and the count are one SQL statement, so requests arriving together can
        never go over the limit.
        """
        ...

    async def remember_places(self, conversation_id: str, spots: list[FoundSpot]) -> None:
        """Keeps the places find_place gave the agent in this call (each place once; a
        place found in the area once stays in the area). More than `MOST_SPOTS` at once
        is an error, never a quiet cut: a place the agent got must be remembered."""
        ...

    async def found_places(self, conversation_id: str) -> list[FoundSpot]:
        """Every place find_place gave the agent in this call."""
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

    async def get_job(self, conversation_id: str, job: int) -> SavedJob | None:
        rows = await self._rows(
            "SELECT status, details, saves, priced_trip,"
            " CAST(strftime('%s', 'now') - strftime('%s', updated_at) AS INTEGER) AS seconds_ago"
            " FROM jobs WHERE conversation_id = ? AND job = ?",
            conversation_id,
            job,
        )
        if not rows:
            return None
        row = rows[0]
        return SavedJob(
            row["status"],
            row["details"],
            int(row["saves"]),
            row["priced_trip"],
            int(row["seconds_ago"]),
        )

    async def save_job(
        self,
        conversation_id: str,
        job: int,
        seen_saves: int,
        status: str,
        details: str,
        price: PriceUpdate,
    ) -> bool:
        # "from_quote": these three come from this job's saved quote. "keep": a saved job
        # keeps its own. "none", or "keep" for a new job: NULL (a CASE with no match).
        from_quote = "(SELECT {} FROM quotes WHERE conversation_id = ? AND job = ?)"
        quoted_price = from_quote.format("price_cents")
        discount = from_quote.format("discount_cents")
        trip = from_quote.format("details")
        use_quote = (price, conversation_id, job)
        if seen_saves == 0:
            # A new job. If another save made it a moment ago, this changes nothing.
            changed = await self._run(
                "INSERT INTO jobs (conversation_id, job, status, details,"
                " price_cents, discount_cents, priced_trip) VALUES (?, ?, ?, ?,"
                f" CASE WHEN ? = 'from_quote' THEN {quoted_price} END,"
                f" CASE WHEN ? = 'from_quote' THEN {discount} END,"
                f" CASE WHEN ? = 'from_quote' THEN {trip} END)"
                " ON CONFLICT (conversation_id, job) DO NOTHING",
                conversation_id,
                job,
                status,
                details,
                *use_quote,
                *use_quote,
                *use_quote,
            )
        else:
            changed = await self._run(
                "UPDATE jobs SET status = ?, details = ?,"
                f" price_cents = CASE ? WHEN 'from_quote' THEN {quoted_price}"
                " WHEN 'keep' THEN price_cents END,"
                f" discount_cents = CASE ? WHEN 'from_quote' THEN {discount}"
                " WHEN 'keep' THEN discount_cents END,"
                f" priced_trip = CASE ? WHEN 'from_quote' THEN {trip}"
                " WHEN 'keep' THEN priced_trip END,"
                " saves = saves + 1, updated_at = datetime('now')"
                " WHERE conversation_id = ? AND job = ? AND saves = ?",
                status,
                details,
                *use_quote,
                *use_quote,
                *use_quote,
                conversation_id,
                job,
                seen_saves,
            )
        return changed == 1

    async def spend_google(self, day: str, scope: str, api: str, limit: int) -> bool:
        if limit <= 0:
            return False
        # A new row starts at 1. An existing one counts up only while it's under the limit;
        # at the limit, the update's WHERE stops it and no row changes.
        changed = await self._run(
            "INSERT INTO google_use (day, scope, api, used) VALUES (?, ?, ?, 1)"
            " ON CONFLICT (day, scope, api) DO UPDATE SET used = used + 1 WHERE used < ?",
            day,
            scope,
            api,
            limit,
        )
        return changed == 1

    async def remember_places(self, conversation_id: str, spots: list[FoundSpot]) -> None:
        if len(spots) > MOST_SPOTS:
            raise ValueError(f"Can't remember {len(spots)} places at once")
        if not spots:
            return
        values: list[Any] = []
        for spot in spots:
            values += [conversation_id, spot.lat, spot.lng, int(spot.in_area)]
        rows = ", ".join("(?, ?, ?, ?)" for _ in spots)
        await self._run(
            "INSERT INTO found_places (conversation_id, lat, lng, in_area)"
            f" VALUES {rows} ON CONFLICT (conversation_id, lat, lng)"
            " DO UPDATE SET in_area = max(in_area, excluded.in_area)",
            *values,
        )

    async def found_places(self, conversation_id: str) -> list[FoundSpot]:
        rows = await self._rows(
            "SELECT lat, lng, in_area FROM found_places WHERE conversation_id = ?",
            conversation_id,
        )
        return [
            FoundSpot(float(row["lat"]), float(row["lng"]), bool(row["in_area"])) for row in rows
        ]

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
