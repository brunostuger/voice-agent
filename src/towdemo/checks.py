"""The code checks: mistakes plain Python can find in a finished call, with no AI.

Each one comes from a real way a phone agent goes wrong. They read the call's record (what
was said, which tools ran and what the tools answered). When the record isn't clear, the
agent gets the benefit of the doubt:

- It promised to look something up or save it, and never did.
- It said a house number that no lookup gave and the caller never said.
- It said a price that no tool gave and the caller never said.
- It asked the same question again, word for word, after the caller answered it, or it asked
  about the car, its color or neutral when the caller had already said it.
- It left the caller waiting in silence for more than 8 seconds.
- It said goodbye and didn't hang up.

They read English and the most common Spanish lines. What they can't read, they don't judge:
prices in Spanish words, and house numbers the agent says in words.
"""

import re
from dataclasses import dataclass
from typing import Literal

from towdemo.call_record import CallRecord, Line, ToolUse
from towdemo.numbers import dollars_in, numbers_in, spelled_out
from towdemo.pricing import PRICES

LONGEST_SILENCE = 8.0
"""Seconds of silence a caller should never have to sit through."""
LETTERS_A_SECOND = 19.0
"""How fast the agent talks (measured on 7 real calls, December 2026: 18 to 21)."""
LONG_WAITS = {"apply_discount", "caller_asked_to_wait"}
"""Tools that take long on purpose: the agent asks the caller to hold for the discount, and
waits when the caller asks it to."""

PROMISE = re.compile(
    r"(?<!\bin )(?<!\bin just )\b(?:one|just a|give me a) (?:sec|second|moment)"
    r"(?=\s*(?:[,.!?…]|$)|\s+(?:while|for|please|and|let|i|i'll)\b)"
    r"|\b(?:pull|look) (?:that|it|this|them) up\b|\blet me (?:check|look)\b"
    r"|\bget (?:this|that|it|all of this) saved\b"
    r"|(?<!\ben )\bun (?:momento|momentito|segundo)"
    r"(?=\s*(?:[,.!?…]|$)|\s+(?:mientras|por favor|y)\b)"
    r"|\bd[eé]jame (?:buscar|revisar|checar)",
    re.IGNORECASE,
)
"""Words that say "I'm about to look or save", like "one sec" or "I'll pull that up". Not "a
second number", "in one moment" or "en un momento", and never inside a question."""
QUESTION = re.compile(r"[^.!?…]*\?")
INTERRUPTS = re.compile(
    r"\b(?:wait|no|hold on|hang on|actually|never ?mind|espera|espere)\b", re.IGNORECASE
)
"""Short words that stop the agent, like "wait, no", so it has to answer them first."""
GOODBYE = re.compile(
    r"\b(?:have a good one|take care(?! of)|see you in a bit|talk to you soon|goodbye|bye)\b"
    r"|\b(?:que le vaya bien|cu[ií]dese|adi[oó]s|nos vemos)\b",
    re.IGNORECASE,
)
STREET = re.compile(
    r"\b(\d{1,6}) (?:[A-Z0-9][\w'.-]* ){1,4}"
    r"(?:Street|Avenue|Boulevard|Road|Drive|Lane|Way|Place|Court|Highway|Circle|Terrace"
    r"|Parkway|Square|Trail|St|Ave|Blvd|Rd|Dr|Ln|Hwy|Pkwy)\b"
)
"""A house number and a street, like "1700 East Starlight Road"."""
FINE_TO_REPEAT = re.compile(
    r"\bcorrect\b|\bright\b|\bwould you like\b|\bwant me to\b|\banything else\b|\bhelp you\b"
    r"|\bstill there\b|\bwhich one\b|\bcorrecto\b|\balgo m[aá]s\b",
    re.IGNORECASE,
)
"""Questions a good call can ask twice: reading a new place back, a new price, still there?"""
STILL_THERE = re.compile(
    r"\bstill (?:there|with me)\b|\bare you there\b|\b(?:sigue|est[aá]) ah[ií]\b", re.IGNORECASE
)
"""What the agent asks a caller who went quiet, so the silence before it was the caller's."""
NO_ANSWER = re.compile(
    r"\?|\b(?:again|repeat|(?:didn't|did not|can't) (?:hear|catch|get)|hold on|hang on|wait"
    r"|(?:one|a) (?:sec|second|moment)|un (?:momento|segundo)|otra vez|rep[ií]t\w*"
    r"|no (?:(?:te|le|lo|la) )*(?:escuch|o[ií]|entend)\w*|espera|espere)\b"
    r"|^\W*(?:um+|uh+|hmm+|eh|oh|ok|okay|sorry|hello|what|qu[eé]|perd[oó]n)\W*$",
    re.IGNORECASE,
)
"""Something a caller says that doesn't answer the question: "sorry, I didn't catch that",
"hold on" or only "um". Asking again after it is fair."""
MAKES = (
    "acura|audi|bmw|buick|cadillac|chevrolet|chevy|chrysler|dodge|fiat|ford|gmc|honda|hyundai"
    "|infiniti|jaguar|jeep|kia|lexus|lincoln|mazda|mercedes|mini cooper|mitsubishi|nissan|pontiac"
    "|porsche|ram|rivian|saturn|scion|subaru|tesla|toyota|volkswagen|volvo|vw"
)
COLORS = "black|white|silver|gr[ae]y|red|blue|green|gold|beige|brown|maroon|tan|orange|yellow"
THEIR_CAR = (
    r"\b(?:my|(?:it's|it is|my (?:car|truck|van|suv) is|i have|i've got|i got|i'm driving) an?)"
)
THE_CAR = r"(?:it|(?:the|your) (?:car|vehicle|truck|suv|van))"
SAID_BEFORE = (
    # "my gray 2015 Honda Civic": the year, the make, and a model with a capital or a number
    (
        re.compile(rf"(?i:{THEIR_CAR}(?: \w+){{0,2}} (?:19|20)\d\d (?:{MAKES})) [A-Z0-9]"),
        re.compile(r"\byear,? make,? and model\b", re.IGNORECASE),
    ),
    (
        re.compile(
            rf"{THEIR_CAR}(?: \w+)? (?:{COLORS}) (?:(?:19|20)\d\d )?(?:{MAKES})\b", re.IGNORECASE
        ),
        re.compile(rf"\bwhat color(?:'s| is) {THE_CAR}\b", re.IGNORECASE),
    ),
    # Only at the start of a thought, so "I can't tell whether it goes into neutral" isn't one
    (
        re.compile(
            r"(?:^|[,.;] |\b(?:and|but|yes|yeah|yep) )"
            r"(?:it(?:'s| is| goes| does go| won't go| doesn't go)|i(?:'ve)? (?:already )?put it)"
            r" (?:in|into) neutral\b",
            re.IGNORECASE,
        ),
        re.compile(r"\bdoes it go (?:in|into) neutral\b", re.IGNORECASE),
    ),
)
"""What a caller may say before being asked, and the question it already answers: "my gray 2015
Honda Civic" answers "what's the year, make and model?" and "what color is it?". These are the
most common English ways to say it. What they don't catch isn't judged."""
CHANGED = re.compile(
    r"\b(?:actually|instead|another|other|different|sorry|wrong|what if|also|too|two|second|both"
    r"|hit|hold on|hang on|wait|and (?:an?|my)|rear.ended|crashed|ran into|as well|dealer\w*"
    r"|is fine)\b|\bno,|'s (?:car|truck|van|suv)\b",
    re.IGNORECASE,
)
"""Words that say something changed or that there's a second car, so asking again is fair."""
UNSURE = re.compile(r"\b(?:maybe|not sure|don't know|can't tell|or (?:park|not))\b", re.IGNORECASE)
"""A caller who isn't sure hasn't answered."""
LONGEST_OKAY = 3
"""A caller's answer with more words than this ("okay, thank you") says something new."""
SHORTEST_QUESTION = 4
"""Fewer words than this ("And the color?") can be a fair follow-up."""

type Kind = Literal[
    "broken_promise", "made_up_address", "made_up_price", "asked_twice", "silence", "no_hang_up"
]


@dataclass(frozen=True)
class Mistake:
    kind: Kind
    said: str
    """The agent's own words that show it."""


def find_mistakes(record: CallRecord) -> list[Mistake]:
    """Every kind of mistake in the call, each kind once (its first time)."""
    checks = (
        broken_promise,
        made_up_address,
        made_up_price,
        asked_again,
        long_silence,
        no_hang_up,
    )
    return [mistake for check in checks if (mistake := check(record))]


def broken_promise(record: CallRecord) -> Mistake | None:
    """The agent said "one sec, I'll pull that up" and then no tool ran before it spoke again.
    A caller saying "okay" in between changes nothing. A caller who right away says something
    longer ("oh wait, take it to the Rose Bowl instead") or stops the agent ("wait, no") gets
    an answer first, so that promise doesn't count. Neither does one the caller hangs up on."""
    promise: Line | None = None
    for event in record.events:
        if isinstance(event, ToolUse):
            promise = None
        elif event.by_caller:
            right_away = promise and event.at - _end_of(promise) <= LONGEST_SILENCE
            says_more = len(event.text.split()) > LONGEST_OKAY or INTERRUPTS.search(event.text)
            if right_away and says_more:
                promise = None
        else:
            if promise:
                return Mistake("broken_promise", promise.text)
            promise = event if PROMISE.search(QUESTION.sub("", event.text)) else None
    if promise and record.seconds - _end_of(promise) > LONGEST_SILENCE:
        return Mistake("broken_promise", promise.text)
    return None


def made_up_address(record: CallRecord) -> Mistake | None:
    """The agent said a house number that wasn't in any tool's answer so far, and that the
    caller hadn't said either."""
    known: set[int] = set()
    for event in record.events:
        if isinstance(event, ToolUse):
            known |= numbers_in(event.answer)
        elif event.by_caller:
            known |= numbers_in(event.text) | spelled_out(event.text)
        else:
            for address in STREET.finditer(event.text):
                if int(address.group(1)) not in known:
                    return Mistake("made_up_address", address.group())
    return None


def made_up_price(record: CallRecord) -> Mistake | None:
    """The agent said an amount of money that wasn't in any tool's answer so far, and that
    the caller hadn't said either ("could you do one twenty?")."""
    known = {PRICES.storage_per_day // 100}  # the agent knows this one from the start
    for event in record.events:
        if isinstance(event, ToolUse):
            known |= dollars_in(event.answer)
        elif event.by_caller:
            known |= numbers_in(event.text)
        elif made_up := dollars_in(event.text) - known:
            return Mistake("made_up_price", f"${min(made_up)}")
    return None


def asked_again(record: CallRecord) -> Mistake | None:
    """The agent asked for something it had already been told, in either of two ways."""
    return asked_twice(record) or already_told(record)


def asked_twice(record: CallRecord) -> Mistake | None:
    """The agent asked a question it already had an answer to, word for word. Not counted:
    a caller who didn't really answer (see NO_ANSWER) or asked it to wait, one of two
    questions asked at once (the caller may have answered only the other), and a second job
    once the first one is saved, because it needs the same details again."""
    asked: set[str] = set()  # since the caller last spoke
    how_many = 0  # questions of any kind since then
    just_answered: set[str] = set()  # by the caller's latest words
    answered: set[str] = set()
    for event in record.events:
        if isinstance(event, ToolUse):
            if event.name == "caller_asked_to_wait":
                answered -= just_answered  # "hold on" wasn't an answer
            elif event.name == "save_call_details":
                answered = set()
        elif event.by_caller:
            just_answered = set()
            if not NO_ANSWER.search(event.text):
                just_answered = asked if how_many == 1 else set()
                answered = answered | just_answered
                asked, how_many = set(), 0
        else:
            questions = {_plain(question) for question in _questions(event.text)}
            if again := questions & answered:
                return Mistake("asked_twice", min(again))
            asked = asked | questions
            how_many += event.text.count("?")
    return None


def already_told(record: CallRecord) -> Mistake | None:
    """The agent asked for the car, its color or neutral after the caller had said it on their
    own. It starts fresh when the caller changes something, and after a price or a booking,
    because a question after that is about another car or another job."""
    told: list[re.Pattern[str]] = []  # the questions the caller's words have answered so far
    for event in record.events:
        if isinstance(event, ToolUse):
            if event.name in ("get_quote", "save_call_details"):
                told = []
        elif event.by_caller:
            if CHANGED.search(event.text):
                told = []
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", event.text):
                if not NO_ANSWER.search(sentence) and not UNSURE.search(sentence):
                    told += [question for said, question in SAID_BEFORE if said.search(sentence)]
        else:
            for asked in _questions(event.text):
                if any(question.search(asked) for question in told):
                    return Mistake("asked_twice", _plain(asked))
    return None


def long_silence(record: CallRecord) -> Mistake | None:
    """The caller sat through more than 8 seconds of silence: before a reply to something
    they said, or while a lookup ran after the agent stopped talking. When the caller is the
    quiet one, or a wait is on purpose, it's nobody's mistake."""
    last: Line | None = None
    working = 0.0
    on_purpose = False
    for event in record.events:
        if isinstance(event, ToolUse):
            if event.name in LONG_WAITS:
                on_purpose = True
            else:
                working += event.seconds
            continue
        if not event.by_caller:
            # The tool starts while the agent is still saying "one sec, I'll pull that up".
            talking = len(last.text) / LETTERS_A_SECOND if last and not last.by_caller else 0.0
            replying = last is not None and last.by_caller and not on_purpose
            replying = replying and not STILL_THERE.search(event.text)
            waited = event.waited if replying else 0.0
            if max(waited, working - talking) > LONGEST_SILENCE:
                return Mistake("silence", event.text)
        last, working, on_purpose = event, 0.0, False
    return None


def no_hang_up(record: CallRecord) -> Mistake | None:
    """The agent's last words were a goodbye, and then the line just stayed open."""
    if record.agent_hung_up or not record.events:
        return None
    last = record.events[-1]
    if isinstance(last, ToolUse) or last.by_caller or not GOODBYE.search(last.text):
        return None
    if record.seconds - _end_of(last) > LONGEST_SILENCE:
        return Mistake("no_hang_up", last.text)
    return None


def _end_of(line: Line) -> float:
    """About when the agent finished saying this, in seconds into the call."""
    return line.at + len(line.text) / LETTERS_A_SECOND


def _questions(text: str) -> list[str]:
    """The questions in what the agent said that it should only have to ask once."""
    sentences = re.findall(r"[^.!?]+\?", text)
    return [
        sentence
        for sentence in sentences
        if len(sentence.split()) >= SHORTEST_QUESTION and not FINE_TO_REPEAT.search(sentence)
    ]


def _plain(text: str) -> str:
    """Only the words, in small letters, so "And what color is it?" matches itself."""
    return " ".join(re.findall(r"[\w']+", text.lower()))
