"""Tests for the daily clean-up: old route lines go, everything else stays."""

import asyncio
import importlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sqlite_d1 import SqliteD1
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


def test_cloudflares_daily_call_reaches_the_database(monkeypatch: pytest.MonkeyPatch) -> None:
    class Entrypoint:
        """What Cloudflare's own class does with the settings (`env`): it keeps them."""

        def __init__(self, ctx: Any, env: Any) -> None:
            self.ctx, self.env = ctx, env

    # Cloudflare's `workers` package only runs on Cloudflare, so a stand-in takes its place.
    asgi = SimpleNamespace(entrypoint=lambda app: Entrypoint)
    monkeypatch.setitem(sys.modules, "workers", SimpleNamespace(asgi=asgi))
    entry = importlib.import_module("entry")
    del sys.modules["entry"]  # it has the stand-in inside, so no other test may get it
    sqlite = SqliteD1()
    save(sqlite, "conv_old", 40)
    worker = entry.Default(None, SimpleNamespace(DB=sqlite))
    # On the Mac's copy of Cloudflare, the `env` handed to the call was empty.
    asyncio.run(worker.scheduled(None, None, None))
    assert all("route" not in (found or "") for found in breakdowns(sqlite, "conv_old"))


def test_cloudflare_runs_it_every_day() -> None:
    text = (ROOT / "wrangler.jsonc").read_text()
    settings = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE))
    [cron] = settings["triggers"]["crons"]
    minute, hour, *every = cron.split()
    assert minute.isdigit() and hour.isdigit() and every == ["*", "*", "*"]
