"""Tests for the price list and the quote engine.

Most of them are random-trip tests (Hypothesis): the computer invents hundreds of
trips and checks that a rule holds for every one, like "a longer trip never costs
less". When a rule breaks, Hypothesis shrinks the trip down to the smallest one
that still breaks it, so the failure is easy to read.
"""

import math
from dataclasses import replace
from fractions import Fraction
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from towdemo.pricing import (
    PRICES,
    TOW_SERVICES,
    Job,
    billed_miles,
    discount,
    dollars,
    price,
)

MILE = 1609.344  # meters, for the readable examples below

services = st.sampled_from(
    ["Tow", "Accident", "Winch Out", "Tire Service", "Fuel Delivery", "Lock-Out", "Jump Start"]
)
tows = st.sampled_from(TOW_SERVICES)
meters = st.integers(min_value=0, max_value=400_000)  # up to about 250 miles
jobs = st.builds(
    Job,
    service=services,
    meters=meters,
    size=st.sampled_from(["car", "pickup_or_van", "motorcycle"]),
    accident=st.booleans(),
    winching=st.booleans(),
    no_neutral=st.booleans(),
    loaded=st.booleans(),
    after_hours=st.booleans(),
    storage_days=st.integers(min_value=0, max_value=30),
)
EXTRAS = ("accident", "winching", "no_neutral", "loaded", "after_hours")

many = settings(max_examples=1000)


# ---------------------------------------------------------------- examples


def test_a_short_tow_costs_only_the_hook_up() -> None:
    quote = price(Job("Tow", meters=round(3.2 * MILE)))
    assert quote.total == 95_00
    assert quote.miles == 4


def test_every_started_mile_past_the_first_five_counts() -> None:
    quote = price(Job("Tow", meters=round(12.4 * MILE)))
    assert quote.miles == 13
    assert [line.cents for line in quote.lines] == [95_00, 8 * 5_00]
    assert quote.total == 135_00


def test_extras_and_storage_each_get_their_own_line() -> None:
    job = Job(
        "Accident",
        meters=round(30 * MILE),
        size="pickup_or_van",
        after_hours=True,
        storage_days=2,
    )
    labels = [line.label for line in price(job).lines]
    assert labels == [
        "Tow, first 5 miles included",
        "25 more miles at $5 a mile",
        "Pickup or van",
        "Accident",
        "Night or weekend",
        "Storage, 2 days at $50",
    ]
    assert price(job).total == 410_00


def test_roadside_help_is_one_flat_price() -> None:
    assert price(Job("Jump Start")).total == 65_00
    assert price(Job("Jump Start", after_hours=True)).total == 90_00
    assert price(Job("Winch Out")).total == 95_00


def test_the_discount_is_rounded_down_to_whole_dollars() -> None:
    assert discount(185_00) == 18_00  # 10% is $18.50
    assert discount(135_00) == 13_00
    assert discount(65_00) == 6_00
    assert discount(0) == 0


def test_prices_are_written_the_way_they_are_said() -> None:
    assert dollars(185_00) == "$185"
    assert dollars(1_250_00) == "$1,250"
    assert dollars(18_550) == "$185.50"
    assert dollars(-18_00) == "-$18"


def test_billed_miles_round_up() -> None:
    assert billed_miles(0) == 0
    assert billed_miles(1) == 1
    assert billed_miles(1609) == 1
    assert billed_miles(1610) == 2


# ---------------------------------------------------------------- random trips


@many
@given(jobs)
def test_every_price_is_whole_dollars(job: Job) -> None:
    assert price(job).total % 100 == 0


@many
@given(jobs)
def test_the_total_is_the_sum_of_the_lines_and_every_line_costs_something(job: Job) -> None:
    quote = price(job)
    assert quote.total == sum(line.cents for line in quote.lines)
    assert all(line.cents > 0 for line in quote.lines)


@many
@given(tows, meters, meters)
def test_a_longer_trip_never_costs_less(service: str, a: int, b: int) -> None:
    shorter, longer = sorted((a, b))
    assert price(Job(service, meters=shorter)).total <= price(Job(service, meters=longer)).total  # type: ignore[arg-type]


@many
@given(jobs, st.sampled_from(EXTRAS))
def test_an_extra_never_makes_it_cheaper(job: Job, extra: str) -> None:
    flags: dict[str, Any] = {extra: False}
    without = replace(job, **flags)
    flags[extra] = True
    with_it = replace(job, **flags)
    assert price(with_it).total >= price(without).total


@many
@given(jobs, st.integers(min_value=0, max_value=29))
def test_another_storage_day_costs_exactly_one_more_day(job: Job, days: int) -> None:
    if job.service not in TOW_SERVICES:
        return
    one_more = replace(job, storage_days=days + 1)
    assert (
        price(one_more).total - price(replace(job, storage_days=days)).total
        == PRICES.storage_per_day
    )


@many
@given(jobs)
def test_a_tow_never_costs_less_than_the_hook_up(job: Job) -> None:
    if job.service in TOW_SERVICES:
        assert price(job).total >= PRICES.hook_up


@many
@given(jobs, meters)
def test_miles_never_change_a_roadside_price(job: Job, other_meters: int) -> None:
    if job.service not in TOW_SERVICES:
        assert price(job).total == price(replace(job, meters=other_meters)).total


@many
@given(jobs)
def test_the_discount_is_whole_dollars_and_never_more_than_ten_percent(job: Job) -> None:
    total = price(job).total
    off = discount(total)
    assert off % 100 == 0
    assert 0 <= off * 100 <= total * PRICES.discount_percent
    # Rounded down, but never by a whole dollar or more.
    assert total * PRICES.discount_percent - off * 100 < 100 * 100
    assert total - off > 0


@many
@given(st.integers(min_value=0, max_value=10_000_000))
def test_billed_miles_match_exact_math(meters: int) -> None:
    exact = Fraction(meters, 1) / Fraction("1609.344")
    assert billed_miles(meters) == math.ceil(exact)


@many
@given(st.integers(min_value=-10_000_000, max_value=10_000_000))
def test_dollars_can_be_read_back_to_the_same_cents(cents: int) -> None:
    written = dollars(cents)
    negative = written.startswith("-")
    number = written.lstrip("-").lstrip("$").replace(",", "")
    whole, _, rest = number.partition(".")
    back = int(whole) * 100 + int(rest or 0)
    assert (-back if negative else back) == cents
