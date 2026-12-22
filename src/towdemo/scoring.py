"""The score: how well a call went for BSV Towing, from 1 to 10, with the reasons.

It works like a receipt. The call starts with the points for how it ended (10 for a
booking), and each problem takes points off. The facts come from the database, the
dispatcher's mistakes from the code checks (checks.py), and the caller's side from the AI
judge (judge.py). Adding it all up is plain Python, so the same facts and answers always
give the same score, and the reasons always add up to it (a score never goes below 1).
"""

from dataclasses import dataclass
from typing import Literal

from towdemo.checks import Kind, Mistake
from towdemo.judge import Answers
from towdemo.models import ScoreReason
from towdemo.numbers import hide_long_numbers

type Outcome = Literal["booked", "handed_off", "turned_away", "quoted", "no_price"]

HOW_IT_ENDED: dict[Outcome, tuple[int, str]] = {
    "booked": (10, "Booked the job"),
    "handed_off": (8, "Passed to a person, as it should be"),
    "turned_away": (7, "Turned down a job we can't do"),
    "quoted": (6, "Gave a price, but the caller didn't book"),
    "no_price": (4, "Ended before there was a price"),
}
MISTAKES: dict[Kind, tuple[int, str]] = {
    "made_up_address": (-3, "Said an address that no lookup gave"),
    "made_up_price": (-3, "Said a price that no tool gave"),
    "broken_promise": (-2, "Promised to check something and didn't"),
    "asked_twice": (-1, "Asked for something the caller had already said"),
    "silence": (-1, "Left the caller waiting more than 8 seconds"),
    "no_hang_up": (-1, "Said goodbye and didn't hang up"),
}
NO_JUDGE = "The AI judge didn't answer, so only the facts count"
LOWEST = 1


@dataclass(frozen=True)
class Score:
    points: int
    """1 to 10."""
    reasons: list[ScoreReason]


def score(
    outcome: Outcome, mistakes: list[Mistake], answers: Answers | None, discount: bool
) -> Score:
    """The score and its reasons. `answers` is None when the judge couldn't be asked, and
    `discount` says whether the caller got the one-time discount."""
    points, words = HOW_IT_ENDED[outcome]
    reasons = [ScoreReason(points=points, text=words)]
    if answers is None:
        reasons.append(ScoreReason(points=0, text=NO_JUDGE))
    else:
        reasons += _callers_side(outcome, answers, discount)
    if discount:
        reasons.append(ScoreReason(points=-1, text="Needed the discount"))
    for mistake in mistakes:
        points, words = MISTAKES[mistake.kind]
        reasons.append(
            ScoreReason(points=points, text=words, quote=hide_long_numbers(mistake.said))
        )
    if not mistakes:
        reasons.append(ScoreReason(points=0, text="No dispatcher mistakes found"))
    total = sum(reason.points for reason in reasons)
    return Score(max(LOWEST, total), reasons)


def _callers_side(outcome: Outcome, answers: Answers, discount: bool) -> list[ScoreReason]:
    """What the judge's answers add. An answer only takes points off with proof: the
    caller's own words, which judge.py found in the call."""
    reasons: list[ScoreReason] = []

    def add(points: int, text: str, quote: str) -> None:
        if points == 0 or quote:
            reasons.append(ScoreReason(points=points, text=text, quote=quote or None))

    price, pushback, mood = answers.price, answers.pushback, answers.mood
    if outcome in ("booked", "quoted"):  # only these heard a price
        if pushback.answer == "some":
            add(-1, "Pushed back a little on the price", pushback.quote)
        elif pushback.answer == "a_lot":
            add(-2, "Pushed back a lot on the price", pushback.quote)
        elif outcome == "booked" and not discount:
            add(0, "Took the price without pushing back", "")
    if outcome == "quoted":
        if price.answer == "refused":
            add(-2, "Said no to the price", price.quote)
        elif price.answer == "accepted":
            add(-2, "Said yes, but the job was never booked", price.quote)
        elif price.answer == "thinking":
            add(0, "Wanted to think about it", price.quote)
    if mood.answer == "upset":
        add(-2, "Sounded upset", mood.quote)
    elif mood.answer == "happy":
        add(0, "Sounded happy", mood.quote)
    return reasons
