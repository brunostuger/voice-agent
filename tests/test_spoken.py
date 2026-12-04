"""Tests for how places are said out loud."""

import pytest

from towdemo.google import Place, Point
from towdemo.spoken import distance_words, miles_between, say_place, spell_out


@pytest.mark.parametrize(
    ("written", "said"),
    [
        ("W Burbank Blvd", "West Burbank Boulevard"),
        ("Vine St", "Vine Street"),
        ("St Andrews Pl", "Saint Andrews Place"),
        ("1622 N Western Ave Ste A", "1622 North Western Avenue"),
        ("2901 Los Feliz Blvd #130b", "2901 Los Feliz Boulevard"),
        ("Avenue of the Stars", "Avenue of the Stars"),
    ],
)
def test_short_street_words_are_spelled_out(written: str, said: str) -> None:
    assert spell_out(written) == said


@pytest.mark.parametrize(
    ("miles", "words"),
    [(0.4, "less than a mile"), (1.2, "about a mile"), (6.4, "about 6 miles")],
)
def test_distances_are_said_in_words_never_decimals(miles: float, words: str) -> None:
    assert distance_words(miles) == words


def test_a_place_named_after_its_street_is_said_once() -> None:
    pier = Place(
        name="Santa Monica Pier",
        address="200 Santa Monica Pier, Santa Monica, CA 90401",
        lat=34.0,
        lng=-118.5,
        types=("tourist_attraction",),
        street_number="200",
        street="Santa Monica Pier",
        city="Santa Monica",
    )
    assert say_place(pier) == "Santa Monica Pier in Santa Monica"


def test_miles_between_two_known_points() -> None:
    downtown = Point(34.0522, -118.2437)
    santa_monica = Point(34.0195, -118.4912)
    assert 14 < miles_between(downtown, santa_monica) < 15
