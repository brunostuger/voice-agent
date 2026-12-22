"""Tests for the score: the points, the reasons, and that they always add up."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from towdemo.checks import Kind, Mistake
from towdemo.judge import Answers, MoodAnswer, PriceAnswer, PushbackAnswer
from towdemo.scoring import HOW_IT_ENDED, MISTAKES, NO_JUDGE, Outcome, score

PRICES = ["accepted", "thinking", "refused", "no_answer"]
PUSHBACKS = ["none", "some", "a_lot"]
MOODS = ["happy", "calm", "upset"]


def judged(
    price: str = "accepted", pushback: str = "none", mood: str = "calm", quote: str = "Hmm."
) -> Answers:
    return Answers(
        price=PriceAnswer.model_validate({"answer": price, "quote": quote}),
        pushback=PushbackAnswer.model_validate({"answer": pushback, "quote": quote}),
        mood=MoodAnswer.model_validate({"answer": mood, "quote": quote}),
    )


def test_a_clean_booking_is_a_10_and_says_why() -> None:
    found = score("booked", [], judged(mood="happy"), discount=False)
    assert found.points == 10
    assert [(reason.points, reason.text) for reason in found.reasons] == [
        (10, "Booked the job"),
        (0, "Took the price without pushing back"),
        (0, "Sounded happy"),
        (0, "No dispatcher mistakes found"),
    ]


@pytest.mark.parametrize(
    ("outcome", "answers", "discount", "points"),
    [
        ("booked", judged(pushback="some"), False, 9),
        ("booked", judged(pushback="a_lot"), True, 7),
        ("booked", judged(mood="upset"), False, 8),
        ("booked", judged(price="refused"), False, 10),  # they booked, whatever the judge says
        ("handed_off", judged(price="refused", pushback="a_lot"), False, 8),
        ("turned_away", judged(), False, 7),
        ("quoted", judged(price="thinking"), False, 6),
        ("quoted", judged(price="refused", pushback="some"), False, 3),
        ("quoted", judged(price="accepted"), False, 4),
        ("no_price", judged(price="refused", pushback="a_lot", mood="upset"), False, 2),
    ],
)
def test_the_points(outcome: Outcome, answers: Answers, discount: bool, points: int) -> None:
    assert score(outcome, [], answers, discount).points == points


def test_an_answer_without_proof_takes_no_points() -> None:
    unproven = judged(price="refused", pushback="a_lot", mood="upset", quote="")
    assert score("booked", [], unproven, False).points == 10
    assert score("quoted", [], unproven, False).points == 6


def test_a_mistake_takes_points_and_hides_long_numbers() -> None:
    found = score("booked", [Mistake("asked_twice", "is it 310 555 0147")], judged(), False)
    assert found.points == 9
    [reason] = [reason for reason in found.reasons if reason.points == -1]
    assert reason.text == "Asked for something the caller had already said"
    assert reason.quote == "is it [long number]"


def test_without_the_judge_only_the_facts_count() -> None:
    found = score("booked", [], None, discount=True)
    assert found.points == 9
    assert NO_JUDGE in [reason.text for reason in found.reasons]


def test_a_discounted_booking_didnt_take_the_price_as_it_was() -> None:
    words = [reason.text for reason in score("booked", [], judged(), discount=True).reasons]
    assert "Took the price without pushing back" not in words


KINDS: list[Kind] = list(MISTAKES)


@given(
    st.sampled_from(list(HOW_IT_ENDED)),
    st.lists(st.sampled_from(KINDS), unique=True),
    st.none()
    | st.builds(
        judged,
        st.sampled_from(PRICES),
        st.sampled_from(PUSHBACKS),
        st.sampled_from(MOODS),
        st.sampled_from(["", "Hmm."]),
    ),
    st.booleans(),
)
def test_any_call_scores_1_to_10_and_the_reasons_add_up(
    outcome: Outcome, kinds: list[Kind], answers: Answers | None, discount: bool
) -> None:
    found = score(outcome, [Mistake(kind, "words") for kind in kinds], answers, discount)
    assert 1 <= found.points <= 10
    assert found.points == max(1, sum(reason.points for reason in found.reasons))
