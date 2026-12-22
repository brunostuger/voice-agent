"""Tests for the daily clean-up: old route lines go, everything else stays. Also that
Cloudflare's timers reach the clean-up and the sweep for calls that need a review."""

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
from towdemo.board import BOARD_HOURS
from towdemo.cleanup import ROUTE_DAYS, clean_up
from towdemo.database import D1Database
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
    save(sqlite, "conv_old", 40)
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
