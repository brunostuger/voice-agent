"""Tests for reading numbers people say out loud."""

import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from towdemo.numbers import (
    ONES,
    TENS,
    dollars_in,
    hide_long_numbers,
    hide_numbers,
    numbers_in,
    spelled_out,
)


def in_words(number: int) -> str:
    """165 as "one hundred sixty-five", the way ElevenLabs writes what the agent said."""
    if number >= 1000:
        rest = f" {in_words(number % 1000)}" if number % 1000 else ""
        return f"{in_words(number // 1000)} thousand{rest}"
    if number >= 100:
        rest = f" {in_words(number % 100)}" if number % 100 else ""
        return f"{ONES[number // 100 - 1]} hundred{rest}"
    if number >= 20:
        ones = f"-{ONES[number % 10 - 1]}" if number % 10 else ""
        return TENS[number // 10 - 2] + ones
    return ONES[number - 1]


@given(st.integers(min_value=1, max_value=99_999))
def test_every_price_reads_back_from_words_and_from_digits(number: int) -> None:
    said = f"So it's going to be {in_words(number)} dollars. I can have a driver there."
    assert dollars_in(said) == {number}
    assert dollars_in(f"That's ${number:,}.") == {number}
    assert dollars_in(f"That's {number} dollars.") == {number}


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("Could you do one twenty?", {120}),
        ("a hundred and sixty is a lot", {160}),
        ("from one hundred sixty down to one hundred forty-four", {160, 144}),
        ("about thirty to forty-five minutes", {30, 45}),
        ("three one zero", {3, 1}),
        ("a 2015 Honda", {2015}),
        ("someone often mentioned the weight", set()),
        ("", set()),
    ],
)
def test_numbers_without_dollars(text: str, numbers: set[int]) -> None:
    assert numbers_in(text) == numbers
    assert dollars_in(text) == set()


def test_only_the_number_right_before_dollars_is_money() -> None:
    text = "It takes thirty minutes and costs sixty-five dollars or 50 bucks, son 20 dólares."
    assert dollars_in(text) == {65, 50, 20}
    assert dollars_in("$45.50 for 2 gallons") == {45}


@pytest.mark.parametrize(
    "number",
    [
        "310-555-0147",
        "+1 (310) 555-0147",
        "310, 555, 0147",
        "3 1 0, 5 5 5, 0 1 4 7",
        "3-1-0, 5-5-5, 0-1-4-7",
        "310 555",  # the first half, when the caller stops for a moment
        "three one zero, five five five, zero one four seven",
        "three one zero, triple five, oh one four seven",
        "three ten, five fifty-five, oh one forty-seven",
        "tres uno cero, cinco cinco cinco, cero uno cuatro siete",
        "tres diez, cinco cincuenta y cinco, cero uno cuarenta y siete",
        "310 five five five 0147",
        "310, um, 555, uh, 0147",
        "three one zero… five five five… zero one four seven",
        "310;555;0147",
        "310:555:0147",
        "310. Then 555. Then 0147",
        "310 dash 555 dash 0147",
        "tres uno cero guion cinco cinco cinco guion cero uno cuatro siete",
        "310? 555? 0147",
        "¿310? ¡555! 0147",
        "48213? 4",
        "three ten, six hundred, twelve hundred",
        "three ten six hundred twelve hundred",
        "six hundred twelve hundred",
        "eight hundred five hundred twelve twelve",
        "ochocientos quinientos doce doce",
        "trescientos diez, seiscientos, mil doscientos",
        "tres diez, quinientos, cero uno cuarenta y siete",
    ],
)
def test_a_phone_number_said_in_one_go_is_hidden(number: str) -> None:
    assert hide_long_numbers(f"It's {number}, thanks.") == "It's [long number], thanks."


@pytest.mark.parametrize(
    "text",
    [
        "So it's one hundred sixty dollars. About thirty to forty-five minutes.",
        "Could you do one twenty? $160 is a lot.",
        "A 2015 Honda at 1700 East Starlight Road.",
        "Tengo dos carros, uno o dos kilómetros.",
        "I only called once. Oh, no one came.",
        "One hundred sixty-five dollars? That's a lot. One hundred forty?",
        "It's twelve hundred, or one thousand two hundred fifty dollars.",
        "Son ciento sesenta y cinco dólares, o mil doscientos.",
        "It's a 2015 F150, and someone hit it.",
        "165? 145 and I'll take it.",
        "Ciento sesenta o ciento cuarenta.",
        "¿Ciento sesenta y cinco o ciento cuarenta y cinco?",
        "Two hundred. One eighty and I'll take it.",
        "One hundred sixty. One hundred forty-five and you've got a deal.",
        "One sixty-five? One forty-five and I'll take it!",
    ],
)
def test_prices_years_and_house_numbers_stay(text: str) -> None:
    assert hide_long_numbers(text) == text


@pytest.mark.parametrize("mark", ["(", "+", "(+", "¿", " ", "? ", "um ", "1 (", "cient"])
def test_a_long_run_of_marks_is_read_quickly(mark: str) -> None:
    """The review reads up to 40,000 letters a visitor may have typed, in 1 second of computing.
    A pattern that starts over at every bracket would take many seconds for this."""
    text = (mark * 40_000)[:40_000]
    started = time.perf_counter()
    hide_long_numbers(text)
    hide_numbers(text)
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        ("My policy is AB1234567.", "My policy is AB[long number]."),
        ("Claim CLM-0012-3456, please.", "Claim CLM-[long number], please."),
    ],
)
def test_digits_stuck_to_letters_are_hidden_too(said: str, shown: str) -> None:
    assert hide_long_numbers(said) == shown


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("one seven zero zero East Starlight Road", {1700}),
        ("It's 1-7-0-0, on Starlight", {1700}),
        ("uno siete cero cero", {1700}),
        ("oh one four seven", {147}),
        ("Unit B2, 1-7-0-0 East Starlight", {1700}),
        ("Is it 5? 1-7-0-0 East Starlight", {5, 1700}),
        ("You got that? One seven zero zero! Two?", {1700, 2}),
        ("1700 East Starlight Road", set()),
        ("forty two hundred", set()),
        ("My car won't start", set()),
    ],
)
def test_a_number_given_digit_by_digit(text: str, numbers: set[int]) -> None:
    assert spelled_out(text) == numbers
