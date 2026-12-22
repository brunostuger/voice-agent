"""Tests for the code checks: each mistake is found, and good calls stay clean."""

import json

import pytest

from made_up_calls import (
    BOOKED_CALL,
    PRICE,
    Turns,
    agent,
    caller,
    elevenlabs_call,
    found,
    tool,
)
from towdemo.call_record import parse_record
from towdemo.checks import find_mistakes

LOOK_UP = agent("Okay, one sec, I'll pull that up.", 10)


def mistakes(*parts: Turns, **changes: object) -> list[tuple[str, str]]:
    record = parse_record(elevenlabs_call(*parts, **changes))
    return [(mistake.kind, mistake.said) for mistake in find_mistakes(record)]


def test_a_good_call_has_no_mistakes() -> None:
    assert mistakes(*BOOKED_CALL) == []


def test_an_empty_call_has_no_mistakes() -> None:
    assert mistakes() == []


# Promises


@pytest.mark.parametrize(
    "promise",
    [
        "Okay, let me pull that up.",
        "One moment while I get this saved.",
        "Let me check on that for you.",
        "Un momento, por favor.",
        "One moment for the quote, please.",
        "Okay, one sec while I get all of this down.",
        "Un momento mientras lo busco",
    ],
)
def test_a_promise_with_no_lookup_is_a_mistake(promise: str) -> None:
    broken = [("broken_promise", promise)]
    assert mistakes(agent(promise), caller("Okay?"), agent("What's the address?")) == broken
    # The worst one: nothing ever happens, and the caller gives up.
    assert mistakes(agent(promise, 10), seconds=60, ended="Client disconnected: 1000") == broken


@pytest.mark.parametrize(
    "said",
    [
        "Is there a second number to reach you?",
        "Good news. I was able to get it down to one forty-four.",
        "The driver will be there in a moment.",
        "The driver will call you in one second.",
        "Can you give me a second number to reach you?",
        "The driver will call you in just one moment.",
        "Can you look it up on your phone?",
        "Would you like me to get this saved for you?",
        "I was able to get it down for you.",
        "¿Tiene un segundo número de teléfono?",
        "El chofer le llama en un momento.",
    ],
)
def test_ordinary_words_arent_a_promise(said: str) -> None:
    assert mistakes(caller("One forty-four."), agent(said), caller("Yes."), agent("Great.")) == []


def test_a_caller_who_changes_their_mind_gets_an_answer_first() -> None:
    change = "Oh wait, take it to the Rose Bowl instead."
    again = [LOOK_UP, tool("find_place", found()), agent("Got it.")]
    assert mistakes(LOOK_UP, caller(change, 13), *again) == []
    for stop in ("Wait, no.", "Hold on.", "Never mind."):
        assert mistakes(LOOK_UP, caller(stop, 13), agent("Sure, what's up?")) == []
    # Half a minute later it isn't an interruption: nothing had happened.
    assert mistakes(LOOK_UP, caller(change, 45), *again)[0][0] == "broken_promise"


def test_a_kept_promise_isnt_a_mistake() -> None:
    answer = tool("find_place", found())
    assert mistakes(LOOK_UP, answer, agent("Got it.")) == []
    assert mistakes(LOOK_UP, caller("Okay."), answer, agent("Got it.")) == []
    # The caller hung up right after it, so there was no time to keep it.
    assert mistakes(LOOK_UP, seconds=14, ended="Client disconnected: 1000") == []


# Made-up facts


def test_an_address_nobody_gave_is_made_up() -> None:
    said = agent("I have the pickup at 421 North Vine Street in Los Angeles. Is that correct?")
    made_up = [("made_up_address", "421 North Vine Street")]
    assert mistakes(caller("I'm on Vine."), said) == made_up
    assert mistakes(said, tool("find_place", found("421 N Vine St, Los Angeles, CA"))) == made_up
    assert mistakes(tool("find_place", found("421 N Vine St, Los Angeles, CA")), said) == []
    assert mistakes(caller("I'm at 421 North Vine."), said) == []
    assert mistakes(caller("Four two one, um, North Vine."), said) == []


def test_other_numbers_arent_addresses() -> None:
    assert (
        mistakes(agent("A 2015 Honda Civic. I'll have a driver there in 30 to 45 minutes.")) == []
    )


def test_a_price_no_tool_gave_is_made_up() -> None:
    said = agent("So it's going to be one hundred fifty dollars.")
    assert mistakes(tool("get_quote", PRICE), said) == [("made_up_price", "$150")]
    assert mistakes(agent("It's $160."), tool("get_quote", PRICE)) == [("made_up_price", "$160")]


def test_prices_from_a_tool_the_caller_or_the_price_list_are_fine() -> None:
    discount = json.dumps({"message_for_agent": "Take off $16, from $160 down to $144."})
    assert (
        mistakes(
            tool("get_quote", PRICE),
            agent("That's one hundred sixty dollars."),
            caller("Could you do one twenty?"),
            agent("I can't do one hundred twenty dollars."),
            tool("apply_discount", discount, 15.8),
            agent("I took off sixteen dollars, so it's one hundred forty-four dollars."),
            agent("Storage at the yard is fifty dollars a day."),
        )
        == []
    )


# Asking twice, silence and goodbyes

COLOR = agent("And what color is it?")


def test_asking_the_same_question_after_the_answer_is_a_mistake() -> None:
    asked_twice = [("asked_twice", "and what color is it")]
    assert mistakes(COLOR, caller("Red."), agent("Okay. And what color is it?")) == asked_twice


@pytest.mark.parametrize(
    "between",
    [
        [caller("What?")],
        [caller("Sorry, I didn't catch that.")],
        [caller("Say that again.")],
        [caller("Um.")],
        [caller("Hang on.")],
        [caller("Just a second.")],
        [caller("Espera.")],
        [caller("No te escuché.")],
        [caller("Let me go outside and see."), tool("caller_asked_to_wait")],
        [caller("Hold on."), caller("One second.")],
        [caller("Hold on."), tool("caller_asked_to_wait")],
        [caller("Red."), tool("save_call_details"), caller("I have another car.")],
        [],
    ],
)
def test_asking_again_is_fine_when_there_was_no_answer_or_its_a_second_job(
    between: list[Turns],
) -> None:
    assert mistakes(COLOR, *between, COLOR) == []


@pytest.mark.parametrize(
    ("said", "asked"),
    [
        ("My white 2021 Tesla Model 3 won't start.", "What's the year, make and model of it?"),
        ("My white 2021 Tesla Model 3 won't start.", "Got it. And what color is it?"),
        ("I have a gray Honda with a flat.", "Okay, and what color is it?"),
        ("Can you help me? My white 2021 Tesla Model 3 died.", "And what color is the car?"),
        ("My car is a gray 2015 Honda Civic.", "What's the year, make and model of it?"),
        ("I've got a dark gray 2015 Honda Civic here.", "What's the year, make and model?"),
        ("It died, but it goes into neutral.", "Okay. Does it go into neutral, do you know?"),
    ],
)
def test_asking_for_what_the_caller_already_said_is_a_mistake(said: str, asked: str) -> None:
    found_in = mistakes(caller(said), agent("Where is it?"), caller("At home."), agent(asked))
    assert [kind for kind, _ in found_in] == ["asked_twice"]


@pytest.mark.parametrize(
    ("said", "asked"),
    [
        ("It's at 2015 Ford Avenue.", "And what color is it?"),
        ("My 2015 Honda won't start.", "And what color is it?"),
        ("I have a gray Honda.", "What's the year, make and model of it?"),
        ("It's a red building.", "And what color is it?"),
        ("What do you mean, into neutral?", "The letter N. Does it go into neutral?"),
        ("I'm not sure it goes into neutral.", "Can you try if it goes into neutral?"),
        ("Why do you need to know if it goes into neutral", "Does it go into neutral, though?"),
        ("A red Ford is blocking my driveway.", "And what color is it?"),
        ("My white Tesla hit a gray 2015 Honda.", "What's the year, make and model of yours?"),
        ("I'm at 2015 Ford Avenue.", "What's the year, make and model of the vehicle?"),
        ("It's a red Ford. Sorry, not red.", "Okay, so what color is it?"),
        ("I can't tell whether it goes into neutral.", "Okay, does it go into neutral?"),
        ("I don't remember how to put it in neutral.", "Okay, does it go into neutral?"),
        ("It's a black 2020 BMW that hit me.", "Okay, and what color is your car?"),
        ("My red 2015 Honda Civic and a truck.", "And the year, make and model of the truck?"),
        ("My 2015 Honda won't start.", "What's the year, make and model of it?"),
        ("My gray Honda died.", "Just to confirm, the color is gray?"),
        ("My gray Honda is at a big store.", "What color is the building?"),
        ("It's a red mini mall on Vermont.", "Okay, and what color is it?"),
        ("It's a blue Ford dealership.", "Okay, and what color is it?"),
        ("It's a black 2020 BMW X5 that rear-ended me.", "Okay, and what color is it?"),
        ("My gray Honda is fine. It's my truck that died.", "Okay, and what color is it?"),
        ("It's in neutral or park, I can't tell.", "Okay, does it go into neutral?"),
        ("I don't know, it's in neutral maybe.", "Okay, does it go into neutral?"),
    ],
)
def test_asking_for_what_is_still_missing_is_fine(said: str, asked: str) -> None:
    assert mistakes(caller(said), agent(asked)) == []


@pytest.mark.parametrize(
    "then",
    [
        [tool("save_call_details"), caller("And one more tow.")],
        [tool("get_quote"), caller("How much would it be for my truck?")],
        [caller("Actually, tow my wife's car.")],
        [caller("Oh no, hold on, I'm driving my husband's truck today.")],
    ],
)
def test_another_car_needs_its_own_questions(then: list[Turns]) -> None:
    assert mistakes(caller("My red 2015 Honda died."), *then, COLOR) == []


def test_a_real_answer_after_an_um_counts_as_the_answer() -> None:
    assert mistakes(COLOR, caller("Um."), caller("Red."), COLOR)[0][0] == "asked_twice"


def test_one_answer_to_two_questions_leaves_the_other_open() -> None:
    both = agent("What's the zip? And what color is it?")
    assert mistakes(both, caller("Nine zero zero one two."), COLOR) == []


def test_reading_back_and_offering_again_are_fine() -> None:
    price = agent("Would you like me to get this going for you?")
    place = agent("Are both of those correct?")
    assert mistakes(price, caller("Hmm."), price, caller("No."), place, caller("Yes."), place) == []


def test_a_long_silence_is_a_mistake() -> None:
    reply = agent("What's the address?", waited=8.5)
    assert mistakes(caller("Hello."), reply) == [("silence", "What's the address?")]
    slow = [LOOK_UP, tool("find_place", found(), 11.0), agent("Got it.")]
    assert mistakes(*slow) == [("silence", "Got it.")]


def test_a_quiet_caller_isnt_the_agents_silence() -> None:
    still_there = agent("Are you still there?", waited=12)
    assert mistakes(caller("Hi."), agent("What's the address?"), still_there) == []
    assert mistakes(caller("Hold on."), tool("caller_asked_to_wait"), still_there) == []
    assert mistakes(caller("Um, let me see."), still_there) == []
    late = agent("Okay, what's the address?", waited=12)
    assert mistakes(caller("Hi."), agent("One question."), late) == []
    assert mistakes(caller("I'll go look."), tool("caller_asked_to_wait"), late) == []
    assert mistakes(caller("I'll go look."), late)[0][0] == "silence"


def test_waits_that_are_short_shared_or_on_purpose_are_fine() -> None:
    assert mistakes(caller("Hello."), agent("Yes?", waited=7.9)) == []
    # 9 seconds of lookup, but the agent was still talking for the first 2.
    assert mistakes(LOOK_UP, tool("find_place", found(), 9.0), agent("Got it.")) == []
    hold = agent("Let me check with my manager, one moment.")
    assert mistakes(hold, tool("apply_discount", "{}", 15.8), agent("Good news.")) == []
    # Two quick lookups with a word in between are two short waits.
    two = [LOOK_UP, tool("find_place", found(), 6.0), agent("Still here."), LOOK_UP]
    assert mistakes(*two, tool("find_place", found(), 6.0), agent("Got it.")) == []


def test_a_goodbye_that_leaves_the_line_open_is_a_mistake() -> None:
    bye = "Thanks for calling BSV Towing. Take care."
    left_open = {"seconds": 40, "ended": "Client disconnected: 1000"}
    assert mistakes(agent(bye, 10), **left_open) == [("no_hang_up", bye)]
    assert mistakes(agent(bye, 10), caller("Bye."), **left_open) == []
    assert mistakes(agent(bye, 36), **left_open) == []
    assert mistakes(agent(bye, 10), seconds=40) == []
    busy = "My colleague will call you right back to take care of it."
    assert mistakes(agent(busy, 10), **left_open) == []


def test_each_kind_of_mistake_counts_once() -> None:
    price = agent("It's ninety dollars.")
    assert mistakes(price, caller("What?"), price, agent("Or eighty dollars.")) == [
        ("made_up_price", "$90")
    ]
