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


@dataclass(frozen=True)
class CallLimits:
    """The demo's call limits (the numbers live in visitors.py)."""

    per_visitor: int
    """Calls one visitor (one ticket, or one phone number) may start each day."""
    per_address: int
    """Calls one internet address may start each day. Looser than per_visitor, because an
    office or a phone network can put many people behind one address."""
    per_day: int
    """Calls the whole demo may start each day."""
    minutes_per_month: int
    """Call minutes the whole demo may use each month."""
    minutes_per_call: int
    """The longest a call can last. A call counts as this long until its real length is known."""


@dataclass(frozen=True)
class NewCall:
    """A demo call about to start, and who it counts against."""

    visitor_id: str
    address_key: str
    phone_key: str
    """The scrambled caller number for a phone call, or "" for a browser call."""
    way: Literal["browser", "phone"]
    day: str
    month: str
    conversation_id: str
    """ElevenLabs' call id, or "" if it isn't known yet."""
    call_sid: str = ""
    """Twilio's id for a phone call, or "" for a browser call."""
    code: str = ""
    """The 4-digit code that started a phone call (used up by then), or "" for a browser call."""
    values_key: str = ""
    """The fingerprint of the opening values given to a browser call, or "" for a phone call."""


@dataclass(frozen=True)
class CallCounts:
    """How much of each limit is used. A visitor is counted each way they can be recognized."""

    by_ticket: int
    """Calls started today with this visitor's ticket."""
    by_address: int
    """Calls started today from this internet address."""
    by_phone: int
    """Calls started today from this phone number (0 when there's no number)."""
    today: int
    """Calls the whole demo started today."""
    month_minutes: int
    """Minutes the whole demo used this month, a call with no known length counted as the
    longest a call can last."""


@dataclass(frozen=True)
class LiveCode:
    """A phone code that still works."""

    code: str
    seconds_left: int


@dataclass(frozen=True)
class CodeOwner:
    """Who a phone code belongs to: the call it starts counts against them."""

    visitor_id: str
    address_key: str


@dataclass(frozen=True)
class FinishedReview:
    """What a call's review found."""

    outcome: str
    score: int | None
    """1 to 10, or None for a call that gets no score."""
    reasons: str
    """The score's reasons, as JSON (a list of `ScoreReason`)."""
    seconds: int
    cost_cents: int | None


@dataclass(frozen=True)
class BoardRow:
    """One of a visitor's calls, joined with one of its saved jobs (or none yet)."""

    conversation_id: str
    started_at: str
    """When the call was started, UTC, like "2026-12-07 23:31:00"."""
    way: str
    """How the call came in: "browser" or "phone"."""
    code: str | None
    """For a phone call, the code typed to start it."""
    job: int | None
    """The job's number in the call, or None when the call has no saved job yet."""
    status: str | None
    details: str | None
    price_cents: int | None
    discount_cents: int | None
    priced_trip: str | None
    breakdown: str | None = None
    """How the price was worked out, as JSON (`PriceBreakdown`), or None."""
    review: FinishedReview | None = None
    """The call's review (the same on each of its rows), or None until it's done."""


@dataclass(frozen=True)
class StartedCall:
    """A demo call our server started, as the review after it needs it."""

    way: str
    """browser or phone."""
    values_key: str | None
    """The fingerprint of a browser call's opening values, or None when there's none."""
    minutes_ago: int
    """How long ago it was started, in whole minutes."""
    reviewed: bool
    """True once its review is done."""


MOST_SPOTS = 20
"""The most places one find_place answer can remember at once (it gives at most a few).
D1 takes at most 100 values per statement, and each place needs 4."""


type OldTable = Literal[
    "quotes",
    "jobs",
    "found_places",
    "call_reviews",
    "phone_codes",
    "visitors",
    "google_use",
    "code_tries",
]
"""The tables whose old rows the daily clean-up deletes. demo_calls isn't one of them: see
`forget_callers`."""
WHEN_MADE: dict[OldTable, str] = {
    "quotes": "quoted_at",
    "jobs": "saved_at",
    "found_places": "found_at",
    "call_reviews": "claimed_at",
    "phone_codes": "made_at",
    "visitors": "made_at",
    "google_use": "day",
    "code_tries": "day",
}
"""The column that says when each table's row was made."""


type PriceUpdate = Literal["from_quote", "none", "keep"]
"""What a save does with the job's price: copy it (with the discount, what was priced and
how the price was worked out) from get_quote's saved quote, clear it, or keep what the
job has."""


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
        breakdown: str = "",
    ) -> int | None:
        """Keeps this job's newest price, replacing the one before, with `breakdown`: how
        it was worked out, as JSON ("" for none).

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
        """Saves the job. The price, the discount, what was priced and how the price was
        worked out only ever come from this job's saved quote (never a number from the
        agent), as `price` says.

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

    async def add_visitor(self, visitor_id: str) -> None: ...

    async def visitor_known(self, visitor_id: str, days: int) -> bool:
        """True if this visitor was added in the last `days` days."""
        ...

    async def count_calls(
        self,
        day: str,
        month: str,
        visitor_id: str,
        address_key: str,
        phone_key: str,
        minutes_per_call: int,
    ) -> CallCounts: ...

    async def start_call(self, call: NewCall, limits: CallLimits) -> bool:
        """Writes the call down, only if every limit still has room for it. False, with
        nothing written, when one doesn't, or when this conversation_id (or this phone
        call's call_sid) is already written.

        The check and the write are one SQL statement, so calls starting together can
        never go over a limit.
        """
        ...

    async def call_counted(self, conversation_id: str, visitor_id: str) -> bool:
        """True if this call was already written down for this visitor."""
        ...

    async def add_code(
        self,
        code: str,
        visitor_id: str,
        address_key: str,
        minutes: int,
        fresh_seconds: int,
        most_per_address: int,
    ) -> bool:
        """Keeps a new phone code for `minutes` minutes. False, with nothing kept, if a code
        with the same digits was made in the last hour (so someone who types an old code late
        never starts another visitor's call), if this visitor already has a code with more
        than `fresh_seconds` left, or if this internet address already has
        `most_per_address` codes that still work. Checked and written in one statement."""
        ...

    async def live_codes_from(self, address_key: str) -> int:
        """How many codes asked for from this internet address still work."""
        ...

    async def code_tries(self, day: str, caller: str) -> int:
        """How many codes `caller` (a scrambled phone number, or "all callers") typed on
        `day`, without counting one."""
        ...

    async def count_code_try(self, day: str, caller: str, limit: int) -> bool:
        """Counts one code typed on the phone, if `caller` (a scrambled phone number, or
        "all callers" for the whole day) typed fewer than `limit` on `day`. False, with
        nothing counted, when it has. One statement, like spend_google. The calls the line
        answers are counted the same way, with "answered " in front of the caller."""
        ...

    async def live_code(self, visitor_id: str, fresh_seconds: int) -> LiveCode | None:
        """This visitor's phone code, if one has more than `fresh_seconds` left."""
        ...

    async def use_code(self, code: str) -> CodeOwner | None:
        """Uses up the code and says whose it is. None if no working code has those digits.
        One statement, so a code can never be used twice."""
        ...

    async def visitor_calls(self, visitor_id: str, hours: int, most: int) -> list[BoardRow]:
        """This visitor's last `most` calls from the last `hours` hours that ElevenLabs gave
        an id, newest first, each joined with its saved jobs in job order."""
        ...

    async def call_jobs(self, conversation_id: str) -> list[BoardRow]:
        """The jobs saved in one call, in job order (empty when there are none)."""
        ...

    async def started_call(self, conversation_id: str) -> StartedCall | None:
        """The call as our server started it, or None if it isn't one of ours."""
        ...

    async def add_unlisted_call(self, conversation_id: str, day: str, month: str) -> None:
        """Writes down a call that wasn't started through start_call, so it counts too. It's
        nobody's: no visitor sees it on their board, and it only counts for the whole demo."""
        ...

    async def forget_call(self, conversation_id: str, minutes: int) -> bool:
        """Deletes a call that never connected, so it no longer counts against anyone. Only
        if it was started more than `minutes` minutes ago, never asked Google anything and has
        no saved job (a call that did was a real one, whatever ElevenLabs says). True if it's
        gone."""
        ...

    async def save_minutes(self, conversation_id: str, minutes: int) -> None:
        """Writes down how many minutes a call counts for in the month's limit, once it's over
        (see `minutes_to_count` in after_call.py)."""
        ...

    async def claim_review(
        self, conversation_id: str, retry_minutes: int, most_tries: int
    ) -> int | None:
        """Takes on the review of a call, and says which try this is (1 for the first). None
        when it's already done, when another review of it started less than `retry_minutes`
        minutes ago, or after `most_tries` tries. One statement, so of two reports arriving
        together only one gets the review."""
        ...

    async def finish_review(self, conversation_id: str, review: FinishedReview) -> bool:
        """Saves the review. False, with nothing changed, if it was already done."""
        ...

    async def calls_to_review(
        self, after_minutes: int, hours: int, retry_minutes: int, most_tries: int, most: int
    ) -> list[str]:
        """The ids of up to `most` calls that still need a review, in any order, so one that
        keeps failing can't hold up the others: started more than `after_minutes` minutes
        and less than `hours` hours ago, and free to claim."""
        ...

    async def forget_callers(self, days: int) -> int:
        """Wipes who made each call started more than `days` days ago: the visitor, the
        scrambled address and phone number, the code, the call's ids and the time of day.
        What's left is a count (the day, browser or phone, the minutes), because the month's
        limit is counted from these rows. Says how many calls it wiped."""
        ...

    async def delete_old(self, table: OldTable, days: int) -> int:
        """Deletes the table's rows made more than `days` days ago, and says how many."""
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
        breakdown: str = "",
    ) -> int | None:
        # The new values are worked out before the old row is replaced, so EXISTS still
        # sees a discount given on this very job. NULL is written in the SQL itself:
        # Cloudflare can't receive Python's None (D1 refuses JavaScript's "undefined").
        await self._run(
            "INSERT OR REPLACE INTO quotes"
            " (conversation_id, job, details, price_cents, discount_cents, breakdown)"
            " VALUES (?, ?, ?, ?, CASE WHEN EXISTS (SELECT 1 FROM quotes"
            "   WHERE conversation_id = ? AND discount_cents IS NOT NULL) THEN ? ELSE NULL END,"
            " NULLIF(?, ''))",
            conversation_id,
            job,
            details,
            price_cents,
            conversation_id,
            discount_if_given,
            breakdown,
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
        # "from_quote": these four come from this job's saved quote. "keep": a saved job
        # keeps its own. "none", or "keep" for a new job: NULL (a CASE with no match).
        from_quote = "(SELECT {} FROM quotes WHERE conversation_id = ? AND job = ?)"
        quoted_price = from_quote.format("price_cents")
        discount = from_quote.format("discount_cents")
        trip = from_quote.format("details")
        breakdown = from_quote.format("breakdown")
        use_quote = (price, conversation_id, job)
        if seen_saves == 0:
            # A new job. If another save made it a moment ago, this changes nothing.
            changed = await self._run(
                "INSERT INTO jobs (conversation_id, job, status, details,"
                " price_cents, discount_cents, priced_trip, breakdown) VALUES (?, ?, ?, ?,"
                f" CASE WHEN ? = 'from_quote' THEN {quoted_price} END,"
                f" CASE WHEN ? = 'from_quote' THEN {discount} END,"
                f" CASE WHEN ? = 'from_quote' THEN {trip} END,"
                f" CASE WHEN ? = 'from_quote' THEN {breakdown} END)"
                " ON CONFLICT (conversation_id, job) DO NOTHING",
                conversation_id,
                job,
                status,
                details,
                *use_quote,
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
                f" breakdown = CASE ? WHEN 'from_quote' THEN {breakdown}"
                " WHEN 'keep' THEN breakdown END,"
                " saves = saves + 1, updated_at = datetime('now')"
                " WHERE conversation_id = ? AND job = ? AND saves = ?",
                status,
                details,
                *use_quote,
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

    async def add_visitor(self, visitor_id: str) -> None:
        await self._run("INSERT INTO visitors (id) VALUES (?)", visitor_id)

    async def visitor_known(self, visitor_id: str, days: int) -> bool:
        rows = await self._rows(
            "SELECT 1 AS known FROM visitors WHERE id = ? AND made_at > datetime('now', ?)",
            visitor_id,
            f"-{days} days",
        )
        return bool(rows)

    async def count_calls(
        self,
        day: str,
        month: str,
        visitor_id: str,
        address_key: str,
        phone_key: str,
        minutes_per_call: int,
    ) -> CallCounts:
        # A browser call has no phone_key, and "" never matches one, so it counts 0 there.
        rows = await self._rows(
            "SELECT"
            " (SELECT count(*) FROM demo_calls WHERE day = ? AND visitor_id = ?) AS by_ticket,"
            " (SELECT count(*) FROM demo_calls WHERE day = ? AND address_key = ?) AS by_address,"
            " (SELECT count(*) FROM demo_calls WHERE day = ? AND phone_key = ?) AS by_phone,"
            " (SELECT count(*) FROM demo_calls WHERE day = ?) AS today,"
            " (SELECT coalesce(sum(coalesce(minutes, ?)), 0) FROM demo_calls WHERE month = ?)"
            " AS month_minutes",
            day,
            visitor_id,
            day,
            address_key,
            day,
            phone_key,
            day,
            minutes_per_call,
            month,
        )
        row = rows[0]
        return CallCounts(
            int(row["by_ticket"]),
            int(row["by_address"]),
            int(row["by_phone"]),
            int(row["today"]),
            int(row["month_minutes"]),
        )

    async def start_call(self, call: NewCall, limits: CallLimits) -> bool:
        # The same counts as count_calls, inside the INSERT's WHERE: the row is only written
        # if all of them have room. NULLIF turns "" into NULL in the SQL itself, because
        # Cloudflare can't receive Python's None. ON CONFLICT with no column covers both
        # unique columns: a conversation_id or a call_sid already written adds nothing.
        changed = await self._run(
            "INSERT INTO demo_calls (conversation_id, visitor_id, address_key, phone_key, way,"
            " day, month, call_sid, code, values_key)"
            " SELECT NULLIF(?, ''), ?, ?, NULLIF(?, ''), ?, ?, ?, NULLIF(?, ''), NULLIF(?, ''),"
            " NULLIF(?, '')"
            " WHERE (SELECT count(*) FROM demo_calls WHERE day = ? AND visitor_id = ?) < ?"
            " AND (SELECT count(*) FROM demo_calls WHERE day = ? AND address_key = ?) < ?"
            " AND (SELECT count(*) FROM demo_calls WHERE day = ? AND phone_key = ?) < ?"
            " AND (SELECT count(*) FROM demo_calls WHERE day = ?) < ?"
            " AND (SELECT coalesce(sum(coalesce(minutes, ?)), 0) FROM demo_calls"
            "   WHERE month = ?) + ? <= ?"
            " ON CONFLICT DO NOTHING",
            call.conversation_id,
            call.visitor_id,
            call.address_key,
            call.phone_key,
            call.way,
            call.day,
            call.month,
            call.call_sid,
            call.code,
            call.values_key,
            call.day,
            call.visitor_id,
            limits.per_visitor,
            call.day,
            call.address_key,
            limits.per_address,
            call.day,
            call.phone_key,
            limits.per_visitor,
            call.day,
            limits.per_day,
            limits.minutes_per_call,
            call.month,
            limits.minutes_per_call,
            limits.minutes_per_month,
        )
        return changed == 1

    async def call_counted(self, conversation_id: str, visitor_id: str) -> bool:
        rows = await self._rows(
            "SELECT 1 AS counted FROM demo_calls WHERE conversation_id = ? AND visitor_id = ?",
            conversation_id,
            visitor_id,
        )
        return bool(rows)

    async def add_code(
        self,
        code: str,
        visitor_id: str,
        address_key: str,
        minutes: int,
        fresh_seconds: int,
        most_per_address: int,
    ) -> bool:
        # A code about to run out doesn't stop its visitor getting a new one, but its place in
        # the address's count stays taken until it really runs out.
        changed = await self._run(
            "INSERT INTO phone_codes (code, visitor_id, address_key, expires_at)"
            " SELECT ?, ?, ?, datetime('now', ?)"
            " WHERE NOT EXISTS (SELECT 1 FROM phone_codes WHERE used_at IS NULL"
            "   AND visitor_id = ? AND expires_at > datetime('now', ?))"
            " AND NOT EXISTS (SELECT 1 FROM phone_codes"
            "   WHERE code = ? AND made_at > datetime('now', '-1 hour'))"
            " AND (SELECT count(*) FROM phone_codes WHERE address_key = ?"
            "   AND used_at IS NULL AND expires_at > datetime('now')) < ?",
            code,
            visitor_id,
            address_key,
            f"+{minutes} minutes",
            visitor_id,
            f"+{fresh_seconds} seconds",
            code,
            address_key,
            most_per_address,
        )
        return changed == 1

    async def live_codes_from(self, address_key: str) -> int:
        rows = await self._rows(
            "SELECT count(*) AS live FROM phone_codes WHERE address_key = ?"
            " AND used_at IS NULL AND expires_at > datetime('now')",
            address_key,
        )
        return int(rows[0]["live"])

    async def code_tries(self, day: str, caller: str) -> int:
        rows = await self._rows(
            "SELECT tries FROM code_tries WHERE day = ? AND caller = ?", day, caller
        )
        return int(rows[0]["tries"]) if rows else 0

    async def count_code_try(self, day: str, caller: str, limit: int) -> bool:
        if limit <= 0:
            return False
        # Counted like spend_google: a new row starts at 1, and an existing one counts up
        # only while it's under the limit.
        changed = await self._run(
            "INSERT INTO code_tries (day, caller, tries) VALUES (?, ?, 1)"
            " ON CONFLICT (day, caller) DO UPDATE SET tries = tries + 1 WHERE tries < ?",
            day,
            caller,
            limit,
        )
        return changed == 1

    async def live_code(self, visitor_id: str, fresh_seconds: int) -> LiveCode | None:
        rows = await self._rows(
            "SELECT code,"
            " CAST(strftime('%s', expires_at) - strftime('%s', 'now') AS INTEGER) AS seconds_left"
            " FROM phone_codes WHERE visitor_id = ? AND used_at IS NULL"
            " AND expires_at > datetime('now', ?) ORDER BY id DESC LIMIT 1",
            visitor_id,
            f"+{fresh_seconds} seconds",
        )
        if not rows:
            return None
        return LiveCode(rows[0]["code"], int(rows[0]["seconds_left"]))

    async def use_code(self, code: str) -> CodeOwner | None:
        # Working codes never share digits (see add_code), so at most one row matches.
        rows = await self._rows(
            "UPDATE phone_codes SET used_at = datetime('now')"
            " WHERE code = ? AND used_at IS NULL AND expires_at > datetime('now')"
            " RETURNING visitor_id, address_key",
            code,
        )
        if not rows:
            return None
        return CodeOwner(rows[0]["visitor_id"], rows[0]["address_key"])

    async def visitor_calls(self, visitor_id: str, hours: int, most: int) -> list[BoardRow]:
        rows = await self._rows(
            "SELECT c.conversation_id, c.started_at, c.way, c.code, j.job, j.status, j.details,"
            " j.price_cents, j.discount_cents, j.priced_trip, j.breakdown,"
            " r.outcome, r.score, r.reasons, r.seconds, r.cost_cents"
            " FROM (SELECT id, conversation_id, started_at, way, code FROM demo_calls"
            "   WHERE visitor_id = ? AND conversation_id IS NOT NULL"
            "   AND started_at > datetime('now', ?) ORDER BY id DESC LIMIT ?) AS c"
            " LEFT JOIN jobs AS j ON j.conversation_id = c.conversation_id"
            " LEFT JOIN call_reviews AS r ON r.conversation_id = c.conversation_id"
            "   AND r.finished_at IS NOT NULL"
            " ORDER BY c.id DESC, j.job",
            visitor_id,
            f"-{hours} hours",
            most,
        )
        return [_board_row(row) for row in rows]

    async def call_jobs(self, conversation_id: str) -> list[BoardRow]:
        rows = await self._rows(
            "SELECT c.conversation_id, c.started_at, c.way, c.code, j.job, j.status, j.details,"
            " j.price_cents, j.discount_cents, j.priced_trip, j.breakdown"
            " FROM demo_calls AS c JOIN jobs AS j ON j.conversation_id = c.conversation_id"
            " WHERE c.conversation_id = ? ORDER BY j.job",
            conversation_id,
        )
        return [_board_row(row) for row in rows]

    async def started_call(self, conversation_id: str) -> StartedCall | None:
        rows = await self._rows(
            "SELECT c.way, c.values_key, r.finished_at IS NOT NULL AS reviewed,"
            " CAST((strftime('%s', 'now') - strftime('%s', c.started_at)) / 60 AS INTEGER)"
            " AS minutes_ago FROM demo_calls AS c LEFT JOIN call_reviews AS r"
            " ON r.conversation_id = c.conversation_id WHERE c.conversation_id = ?",
            conversation_id,
        )
        if not rows:
            return None
        row = rows[0]
        return StartedCall(
            row["way"], row["values_key"], int(row["minutes_ago"]), bool(row["reviewed"])
        )

    async def add_unlisted_call(self, conversation_id: str, day: str, month: str) -> None:
        await self._run(
            "INSERT INTO demo_calls (conversation_id, visitor_id, address_key, way, day, month)"
            " VALUES (?, 'not listed', 'not listed', 'browser', ?, ?) ON CONFLICT DO NOTHING",
            conversation_id,
            day,
            month,
        )

    async def forget_call(self, conversation_id: str, minutes: int) -> bool:
        changed = await self._run(
            "DELETE FROM demo_calls WHERE conversation_id = ?"
            " AND started_at < datetime('now', ?)"
            " AND NOT EXISTS (SELECT 1 FROM google_use WHERE scope = ?)"
            " AND NOT EXISTS (SELECT 1 FROM jobs WHERE conversation_id = ?)",
            conversation_id,
            f"-{minutes} minutes",
            conversation_id,
            conversation_id,
        )
        return changed == 1

    async def save_minutes(self, conversation_id: str, minutes: int) -> None:
        await self._run(
            "UPDATE demo_calls SET minutes = ? WHERE conversation_id = ?", minutes, conversation_id
        )

    async def claim_review(
        self, conversation_id: str, retry_minutes: int, most_tries: int
    ) -> int | None:
        # A new row is the first try. An existing one is only taken over when its review
        # never finished and is too old to still be running; otherwise no row comes back.
        rows = await self._rows(
            "INSERT INTO call_reviews (conversation_id) VALUES (?)"
            " ON CONFLICT (conversation_id) DO UPDATE"
            " SET tries = tries + 1, claimed_at = datetime('now')"
            " WHERE finished_at IS NULL AND claimed_at < datetime('now', ?) AND tries < ?"
            " RETURNING tries",
            conversation_id,
            f"-{retry_minutes} minutes",
            most_tries,
        )
        return int(rows[0]["tries"]) if rows else None

    async def finish_review(self, conversation_id: str, review: FinishedReview) -> bool:
        # A score is never 0 and a call with no known cost sends -1: NULL is written in the
        # SQL itself, because Cloudflare can't receive Python's None.
        changed = await self._run(
            "UPDATE call_reviews SET finished_at = datetime('now'), outcome = ?,"
            " score = NULLIF(?, 0), reasons = ?, seconds = ?, cost_cents = NULLIF(?, -1)"
            " WHERE conversation_id = ? AND finished_at IS NULL",
            review.outcome,
            review.score or 0,
            review.reasons,
            review.seconds,
            -1 if review.cost_cents is None else review.cost_cents,
            conversation_id,
        )
        return changed == 1

    async def calls_to_review(
        self, after_minutes: int, hours: int, retry_minutes: int, most_tries: int, most: int
    ) -> list[str]:
        rows = await self._rows(
            "SELECT c.conversation_id FROM demo_calls AS c LEFT JOIN call_reviews AS r"
            " ON r.conversation_id = c.conversation_id"
            " WHERE c.conversation_id IS NOT NULL AND r.finished_at IS NULL"
            " AND c.started_at < datetime('now', ?) AND c.started_at > datetime('now', ?)"
            " AND (r.conversation_id IS NULL"
            "   OR (r.claimed_at < datetime('now', ?) AND r.tries < ?))"
            " ORDER BY random() LIMIT ?",
            f"-{after_minutes} minutes",
            f"-{hours} hours",
            f"-{retry_minutes} minutes",
            most_tries,
            most,
        )
        return [row["conversation_id"] for row in rows]

    async def forget_callers(self, days: int) -> int:
        # An empty visitor_id marks a call already wiped, so each one is written once.
        return await self._run(
            "UPDATE demo_calls SET visitor_id = '', address_key = '', phone_key = NULL,"
            " conversation_id = NULL, call_sid = NULL, code = NULL, values_key = NULL,"
            " started_at = day"
            " WHERE started_at < datetime('now', ?) AND visitor_id != ''",
            f"-{days} days",
        )

    async def delete_old(self, table: OldTable, days: int) -> int:
        # The names come from WHEN_MADE above, never from outside. A "day" has no time in it,
        # so it's compared with a day.
        made = WHEN_MADE[table]
        cutoff = "date" if made == "day" else "datetime"
        return await self._run(
            f"DELETE FROM {table} WHERE {made} < {cutoff}('now', ?)", f"-{days} days"
        )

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


def _board_row(row: dict[str, Any]) -> BoardRow:
    return BoardRow(
        row["conversation_id"],
        row["started_at"],
        row["way"],
        row["code"],
        None if row["job"] is None else int(row["job"]),
        row["status"],
        row["details"],
        None if row["price_cents"] is None else int(row["price_cents"]),
        None if row["discount_cents"] is None else int(row["discount_cents"]),
        row["priced_trip"],
        row["breakdown"],
        _review(row),
    )


def _review(row: dict[str, Any]) -> FinishedReview | None:
    """The call's review, when the query asked for it and it's done. The calls from before
    reviews were added have one with no outcome, which counts as none."""
    if row.get("outcome") is None:
        return None
    return FinishedReview(
        row["outcome"],
        None if row["score"] is None else int(row["score"]),
        row["reasons"] or "[]",
        int(row["seconds"] or 0),
        None if row["cost_cents"] is None else int(row["cost_cents"]),
    )


def _to_python(value: Any) -> Any:
    """On Cloudflare, rows arrive as JavaScript objects; `to_py()` turns them into dicts."""
    return value.to_py() if hasattr(value, "to_py") else value
