"""Tests for the daily clean-up: old route lines go after a week, everything else before it's
30 days old, and old calls turn into plain counts. Also that Cloudflare's timers reach the
clean-up and the sweep for calls that need a review."""

import asyncio
import importlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from made_up_calls import AGENT, BOOKED_CALL, elevenlabs_call
from sqlite_d1 import SqliteD1
from test_after_call import FakeWeb
from towdemo import visitors
from towdemo.after_call import SWEEP_HOURS
from towdemo.board import BOARD_HOURS
from towdemo.cleanup import KEEP_DAYS, ROUTE_DAYS, CleanUpError, clean_up
from towdemo.database import WHEN_MADE, D1Database, OldTable
from towdemo.models import PriceBreakdown, PriceLine

ROOT = Path(__file__).resolve().parents[1]
TABLES = {"quotes": "quoted_at", "jobs": "saved_at"}

PLAN = PriceBreakdown(
    meters=28_500,
    billed_miles=18,
    lines=[PriceLine(label="Tow", cents=160_00)],
    route=[(34.06, -118.22), (34.01, -118.49)],
).model_dump_json()


def save(sqlite: SqliteD1, call: str, days_ago: float, breakdown: str | None = PLAN) -> None:
    """A price and its job, both saved `days_ago` days ago."""
    ago = f"-{days_ago} days"
    sqlite.connection.execute(
        "INSERT INTO quotes (conversation_id, job, details, price_cents, breakdown, quoted_at)"
        " VALUES (?, 1, '{}', 16000, ?, datetime('now', ?))",
        (call, breakdown, ago),
    )
    sqlite.connection.execute(
        "INSERT INTO jobs (conversation_id, job, status, details, price_cents, breakdown,"
        " saved_at) VALUES (?, 1, 'booked', '{}', 16000, ?, datetime('now', ?))",
        (call, breakdown, ago),
    )


def breakdowns(sqlite: SqliteD1, call: str) -> list[str | None]:
    return [
        sqlite.connection.execute(
            f"SELECT breakdown FROM {table} WHERE conversation_id = ?", (call,)
        ).fetchone()["breakdown"]
        for table in TABLES
    ]


def test_old_route_lines_are_wiped_and_the_price_stays() -> None:
    sqlite = SqliteD1()
    save(sqlite, "conv_old", ROUTE_DAYS + 0.1)
    save(sqlite, "conv_new", ROUTE_DAYS - 0.1)
    asyncio.run(clean_up(D1Database(sqlite)))
    before = PriceBreakdown.model_validate_json(PLAN)
    for found in breakdowns(sqlite, "conv_old"):
        assert found is not None and "route" not in json.loads(found)
        assert PriceBreakdown.model_validate_json(found) == before.model_copy(update={"route": []})
    assert breakdowns(sqlite, "conv_new") == [PLAN, PLAN]


@pytest.mark.parametrize("breakdown", [None, "", "not JSON", "[]", '{"meters": 5}'])
def test_a_price_with_no_route_or_odd_text_never_stops_the_clean_up(breakdown: str | None) -> None:
    sqlite = SqliteD1()
    save(sqlite, "conv_a_odd", 40, breakdown)
    save(sqlite, "conv_b_old", 40)
    assert asyncio.run(D1Database(sqlite).forget_routes(ROUTE_DAYS)) == 2
    assert breakdowns(sqlite, "conv_a_odd") == [breakdown, breakdown]
    assert all("route" not in (found or "") for found in breakdowns(sqlite, "conv_b_old"))


def test_a_second_clean_up_finds_nothing_left() -> None:
    sqlite = SqliteD1()
    save(sqlite, "conv_old", 40)
    database = D1Database(sqlite)
    assert [asyncio.run(database.forget_routes(ROUTE_DAYS)) for _ in range(2)] == [2, 0]


def test_routes_outlive_the_board_and_go_well_before_googles_30_days() -> None:
    assert BOARD_HOURS / 24 < ROUTE_DAYS < 30 - 7


# Everything else, before it's 30 days old


def save_everything(sqlite: SqliteD1, call: str, days_ago: float) -> None:
    """One call and everything the demo saves about it, all made `days_ago` days ago."""
    save(sqlite, call, days_ago)
    ago = f"-{days_ago} days"
    for sql in (
        "INSERT INTO found_places (conversation_id, lat, lng, in_area, found_at)"
        " VALUES (:call, 34.06, -118.22, 1, datetime('now', :ago))",
        "INSERT INTO call_reviews (conversation_id, claimed_at, finished_at, outcome, score,"
        " reasons, seconds) VALUES (:call, datetime('now', :ago), datetime('now', :ago),"
        " 'booked', 10, '[]', 106)",
        "INSERT INTO phone_codes (code, visitor_id, address_key, made_at, expires_at)"
        " VALUES ('0417', :call, 'address', datetime('now', :ago), datetime('now', :ago))",
        "INSERT INTO visitors (id, made_at) VALUES (:call, datetime('now', :ago))",
        "INSERT INTO google_use (day, scope, api, used)"
        " VALUES (date('now', :ago), :call, 'routes', 1)",
        "INSERT INTO code_tries (day, caller, tries) VALUES (date('now', :ago), :call, 1)",
        "INSERT INTO demo_calls (conversation_id, visitor_id, address_key, phone_key, way, day,"
        " month, minutes, call_sid, code, values_key, started_at)"
        " VALUES (:call, 'visitor', 'address', 'phone', 'phone', date('now', :ago),"
        " strftime('%Y-%m', 'now', :ago), 2, 'CA' || :call, '0417', 'key', datetime('now', :ago))",
    ):
        sqlite.connection.execute(sql, {"call": call, "ago": ago})


def everything(sqlite: SqliteD1) -> str:
    """Every row of every table, as text."""
    return "\n".join(
        str(tuple(row))
        for table in [*WHEN_MADE, "demo_calls"]
        for row in sqlite.connection.execute(f"SELECT * FROM {table}")
    )


def how_many(sqlite: SqliteD1) -> dict[str, int]:
    return {
        table: sqlite.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for table in WHEN_MADE
    }


def test_everything_about_an_old_call_goes_and_a_newer_one_stays() -> None:
    sqlite = SqliteD1()
    save_everything(sqlite, "conv_old", KEEP_DAYS + 1.1)
    save_everything(sqlite, "conv_new", KEEP_DAYS - 0.1)
    asyncio.run(clean_up(D1Database(sqlite)))
    assert how_many(sqlite) == dict.fromkeys(WHEN_MADE, 1)
    assert "conv_old" not in everything(sqlite)
    assert everything(sqlite).count("conv_new") >= len(WHEN_MADE)


def test_an_old_call_is_only_a_count_and_its_minutes_still_count() -> None:
    """A call can be 27 days old while its month still runs, so its minutes must stay."""
    sqlite = SqliteD1()
    save_everything(sqlite, "conv_old", KEEP_DAYS + 0.1)
    # An evening call in Los Angeles: its day there is one behind the database's (UTC) date.
    sqlite.connection.execute("UPDATE demo_calls SET day = date(day, '-1 day')")
    before = dict(sqlite.connection.execute("SELECT * FROM demo_calls").fetchone())
    database = D1Database(sqlite)
    assert [asyncio.run(database.forget_callers(KEEP_DAYS)) for _ in range(2)] == [1, 0]
    after = dict(sqlite.connection.execute("SELECT * FROM demo_calls").fetchone())
    kept = {"id", "way", "day", "month", "minutes"}
    assert {name for name, value in after.items() if value} == kept | {"started_at"}
    assert all(after[name] == before[name] for name in kept)
    # Only the day is left of the start, and not UTC's: that one would give away the evening.
    assert after["started_at"] == before["day"] != before["started_at"][:10]
    counts = asyncio.run(database.count_calls(before["day"], before["month"], "x", "x", "x", 5))
    assert (counts.today, counts.month_minutes) == (1, 2)


def test_two_old_calls_can_both_lose_their_ids() -> None:
    sqlite = SqliteD1()
    for call in ("conv_a", "conv_b"):
        save_everything(sqlite, call, KEEP_DAYS + 2)
    assert asyncio.run(D1Database(sqlite).forget_callers(KEEP_DAYS)) == 2


def test_the_clean_up_knows_every_table() -> None:
    """A table added later has to be cleaned up too: this fails until it is."""
    rows = SqliteD1().connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    assert {row["name"] for row in rows} == {*WHEN_MADE, "demo_calls"}


def test_a_review_that_never_finished_goes_too() -> None:
    sqlite = SqliteD1()
    save_everything(sqlite, "conv_old", KEEP_DAYS + 0.1)
    sqlite.connection.execute("UPDATE call_reviews SET finished_at = NULL, outcome = NULL")
    assert asyncio.run(D1Database(sqlite).delete_old("call_reviews", KEEP_DAYS)) == 1


def test_nothing_gets_30_days_old_even_when_one_night_fails() -> None:
    # Up to a day until the night's run, and another if it fails.
    waiting = 2
    # A review counts from when it started: up to SWEEP_HOURS after the call. A row that only
    # has its day (Los Angeles time) goes up to a day later than one with the time.
    late_date = max(SWEEP_HOURS / 24, 1)
    assert KEEP_DAYS + late_date + waiting <= 30
    # Nothing still in use is deleted: a working ticket, the board, the sweep for reviews.
    assert KEEP_DAYS >= visitors.VISITOR_DAYS
    assert max(BOARD_HOURS, SWEEP_HOURS) / 24 < KEEP_DAYS


def test_a_step_that_fails_doesnt_stop_the_others(caplog: pytest.LogCaptureFixture) -> None:
    class HalfBroken(D1Database):
        async def forget_routes(self, days: int) -> int:
            raise ConnectionError("no answer")

        async def delete_old(self, table: OldTable, days: int) -> int:
            if table == "jobs":
                raise ConnectionError("no answer")
            return await super().delete_old(table, days)

    sqlite = SqliteD1()
    save_everything(sqlite, "conv_old", KEEP_DAYS + 2)
    with pytest.raises(CleanUpError):  # so Cloudflare marks the night as failed
        asyncio.run(clean_up(HalfBroken(sqlite)))
    assert how_many(sqlite) == dict.fromkeys(WHEN_MADE, 0) | {"jobs": 1}
    assert caplog.text.count("this step failed") == 2


CLEAN_UP_TIME = "0 10 * * *"
SWEEP_TIME = "*/5 * * * *"


def test_each_of_cloudflares_timers_runs_its_own_job(monkeypatch: pytest.MonkeyPatch) -> None:
    class Entrypoint:
        """What Cloudflare's own class does with the settings (`env`): it keeps them."""

        def __init__(self, ctx: Any, env: Any) -> None:
            self.ctx, self.env = ctx, env

    web = FakeWeb()
    # Cloudflare's `workers` package only runs on Cloudflare, so stand-ins take its place.
    asgi = SimpleNamespace(entrypoint=lambda app: Entrypoint)
    monkeypatch.setitem(sys.modules, "workers", SimpleNamespace(asgi=asgi))
    fetch = SimpleNamespace(WorkersHttpClient=lambda: web)
    monkeypatch.setitem(sys.modules, "towdemo.workers_fetch", fetch)
    entry = importlib.import_module("entry")
    del sys.modules["entry"]  # it has the stand-ins inside, so no other test may get it
    sqlite = SqliteD1()
    save(sqlite, "conv_old", ROUTE_DAYS + 1)
    sqlite.connection.execute(
        "INSERT INTO demo_calls (conversation_id, visitor_id, address_key, way, day, month,"
        " started_at) VALUES ('conv_1234', 'v', 'a', 'browser', '', '', datetime('now', '-1 hour'))"
    )
    env = SimpleNamespace(DB=sqlite, ELEVENLABS_AGENT_ID=AGENT, ELEVENLABS_API_KEY="key")
    web.calls["conv_1234"] = elevenlabs_call(*BOOKED_CALL, conversation_id="conv_1234")
    worker = entry.Default(None, env)

    def reviews() -> int:
        return len(sqlite.connection.execute("SELECT * FROM call_reviews").fetchall())

    # On the Mac's copy of Cloudflare, the `env` handed to the call was empty.
    asyncio.run(worker.scheduled(SimpleNamespace(cron=SWEEP_TIME), None, None))
    assert reviews() == 1
    assert all("route" in (found or "") for found in breakdowns(sqlite, "conv_old"))
    sqlite.connection.execute("DELETE FROM call_reviews")
    asyncio.run(worker.scheduled(SimpleNamespace(cron=CLEAN_UP_TIME), None, None))
    assert all("route" not in (found or "") for found in breakdowns(sqlite, "conv_old"))
    assert reviews() == 0


def test_cloudflare_has_both_timers() -> None:
    text = (ROOT / "wrangler.jsonc").read_text()
    settings = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE))
    assert sorted(settings["triggers"]["crons"]) == sorted([CLEAN_UP_TIME, SWEEP_TIME])
