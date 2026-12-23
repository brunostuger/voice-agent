"""Numbers the way people say them: "one hundred sixty dollars" is 160.

ElevenLabs writes down what the agent said out loud, so its prices come back in words.
This finds the whole numbers in a sentence, in digits or in English words. It also hides
long ones, like phone numbers, and reads numbers given digit by digit.

Two ways of hiding a long number, for two readers: `hide_long_numbers` takes the whole
number out before the AI judge reads a call, and `hide_numbers` leaves the last 4 digits in
what a job saves and shows, because a dispatcher needs those.
"""

import re
from collections.abc import Iterator
from typing import Any

ONES = [
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
VALUES = {word: value for value, word in enumerate(ONES, start=1)} | {
    word: value * 10 for value, word in enumerate(TENS, start=2)
}

_WORD = "(?:" + "|".join([*VALUES, "hundred", "thousand"]) + r")\b"
NUMBER = re.compile(
    r"(?P<sign>\$\s?)?(?P<digits>\d+(?:,\d{3})*)(?:\.\d+)?"  # $1,200 or 160 or 45.50
    rf"|\b(?P<words>(?:a (?=hundred|thousand))?{_WORD}(?:(?:[\s-]| and ){_WORD})*)",
    re.IGNORECASE,
)
DOLLARS_NEXT = re.compile(r"\s*(?:dollars?|bucks?|dólar(?:es)?)\b", re.IGNORECASE)

DIGITS = {word: str(value) for word, value in VALUES.items() if value < 10} | {
    word: str(value)
    for value, word in enumerate(
        ["cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve"]
    )
}
DIGITS |= {"zero": "0", "oh": "0", "o": "0"}
"""The words for one digit, in English and Spanish."""

_SPANISH = (
    r"cero|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce|trece|catorce|quince"
    r"|dieci\w+|veinte|veinti\w+|treinta|cuarenta|cincuenta|sesenta|setenta|ochenta|noventa"
    r"|cien(?:to)?|(?:dos|tres|cuatro|seis|sete|ocho|nove)cient[oa]s|quinient[oa]s"
)
_ROUND = {"hundred": 2, "thousand": 3, "mil": 3}
"""Number words that only add zeros: "six hundred" is 6 with 2 zeros."""
_PIECE = rf"(?:\d+|(?:zero|oh|o|double|triple|doble|{'|'.join([*VALUES, *_ROUND])}|{_SPANISH})\b)"
_MARKS = r"[\s,.;:*…()/_?!¿¡\u2010-\u2015-]"
_BETWEEN = (
    rf"{_MARKS}+(?:(?:and|then|y|um+|uh+|eh|er|hmm+|dash|hyphen|dot|gui[oó]n|punto)\b{_MARKS}*)*"
)
_OPENING = r"(?<![(+¿¡])[(+¿¡]*"
"""The marks before a number. The search starts at the first one only, so a long run of
brackets with no number after it is read once, not once for each bracket."""
PIECES_IN_A_ROW = re.compile(rf"{_OPENING}(?:\b{_PIECE}|\d+)(?:{_BETWEEN}{_PIECE})*", re.IGNORECASE)
"""Digits and number words with only marks and words like "um" between them: "310, um, 555,
0147", "three one zero… triple five" or "tres uno cero". Digits count even when they're stuck
to letters, like a policy number ("AB1234567")."""
_GOES_ON = re.compile(rf"[\s-]+(?:(?:and|y)\s+)?{_PIECE}", re.IGNORECASE)
"""The rest of the same number, right after a word like "hundred": "one hundred sixty"."""
_NEW_HUNDRED = re.compile(
    rf"[\s-]+(?:{_PIECE}[\s-]+hundred\b|(?:\w{{2,6}}c|quin)ient[oa]s\b)", re.IGNORECASE
)
"""Another number that starts right after one: the "twelve hundred" in "six hundred twelve
hundred"."""
_SPANISH_WORD = re.compile(rf"\b(?:{_SPANISH}|mil)\b", re.IGNORECASE)
LONG = 5
"""A number with this many digits is hidden. Prices, years and most house numbers are shorter."""
LONG_WITH_QUESTIONS = 7
"""The same for short numbers with a "?" or a "!" between them: "310? 555? 0147" is a phone
number, and "165? 145 and I'll take it" is two prices the judge needs to see."""


def hide_long_numbers(text: str) -> str:
    """The text with every long number, like a phone number, replaced by "[long number]":
    in digits, or in English or Spanish words. The number has to be said in one go: a caller
    who gives it in three separate turns says three short ones."""

    def hide(found: re.Match[str]) -> str:
        row = found.group()
        parts = [_how_many_digits(part) for part in re.split("[?!]", row)]
        is_long = max(parts) >= LONG or sum(parts) >= LONG_WITH_QUESTIONS
        return "[long number]" if is_long else row

    return PIECES_IN_A_ROW.sub(hide, text)


def _how_many_digits(row: str) -> int:
    """About how many digits a row of pieces has. "0147" is 4, and a word like "seven" or
    "forty" counts as one. "Hundred" adds its zeros only when the number stops there: "six
    hundred" has 3 digits, and "one hundred sixty" doesn't have 5."""
    digits = 0
    in_spanish = _SPANISH_WORD.search(row)
    for piece in re.finditer(_PIECE, row, re.IGNORECASE):
        word = piece.group().lower()
        if word.isdigit():
            digits += len(word)
            continue
        if word == "o" and in_spanish:  # "ciento sesenta o ciento cuarenta": it means "or"
            continue
        zeros = _ROUND.get(word, 2 if "cien" in word or word.startswith("quinien") else 0)
        digits += word not in _ROUND
        goes_on = _GOES_ON.match(row, piece.end())
        if goes_on and zeros == 2 and _NEW_HUNDRED.match(row, piece.end()):
            goes_on = None
        if not goes_on:
            digits += zeros
    return digits


LONG_NUMBER = re.compile(_OPENING + r"\d(?:[\s().\-/_\u2010-\u2015]*\d){6,}\)?")
"""7 digits or more in a row (spaces, dashes of any length, dots, slashes, underscores and
brackets between them allowed): a phone or claim number a caller said inside free text.
Not commas: "gate 1234, 1000 Main St" would lose the gate code the driver needs."""


def hide_numbers(text: str) -> str:
    """A phone or claim number inside free text, like "call my wife at 310-555-0222",
    keeps only its last 4 digits: "call my wife at [number ending in 0222]"."""

    def last4(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group())
        return f"[number ending in {digits[-4:]}]"

    return LONG_NUMBER.sub(last4, text)


SAVED_AS_SAID = {
    "conversation_id",
    "pickup_address",
    "dropoff_address",
    "scheduled_at",
    "vehicle_year",
    "vehicle_make",
    "vehicle_model",
    "vehicle_said",
}
"""The text fields where a long number belongs: the call's id, an address, a date, and a
vehicle ("2015-2016 Honda Civic" or "2020 650 Ninja" has 7 digits or more too)."""


def hide_in_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """What the agent sent, ready to save: in every text field but those, a long number is a
    phone or claim number, so it keeps only its last 4 digits."""
    return {
        name: hide_numbers(value) if isinstance(value, str) and name not in SAVED_AS_SAID else value
        for name, value in fields.items()
    }


def spelled_out(text: str) -> set[int]:
    """The numbers given digit by digit: "two eight zero zero" and "2-8-0-0" are 2800."""
    found: set[int] = set()
    text = re.sub(r"(?<=[^\W\d_])\d+", "", text)  # the 2 in "Unit B2, 1-7-0-0" isn't part of it
    for sentence in re.split("[?!¿¡]", text):  # "Is it 5? 1-7-0-0" is two numbers
        for row in PIECES_IN_A_ROW.finditer(sentence):
            pieces = re.findall(_PIECE, row.group().lower())
            digits = [piece if piece.isdigit() else DIGITS.get(piece, "??") for piece in pieces]
            if all(len(digit) == 1 for digit in digits):
                found.add(int("".join(digits)))
    return found


def numbers_in(text: str) -> set[int]:
    """Every whole number in the text, in digits or words."""
    return {value for value, _ in _numbers(text)}


def dollars_in(text: str) -> set[int]:
    """Every amount of money in the text: "$160", "160 dollars", "one hundred sixty dollars".
    A number with no "$" and no "dollars" isn't one."""
    return {value for value, is_money in _numbers(text) if is_money}


def _numbers(text: str) -> Iterator[tuple[int, bool]]:
    """Each number in the text, and whether it's an amount of money."""
    for found in NUMBER.finditer(text):
        dollars_next = bool(DOLLARS_NEXT.match(text, found.end()))
        if found["digits"]:
            yield int(found["digits"].replace(",", "")), bool(found["sign"]) or dollars_next
            continue
        *others, last = _values(re.findall(_WORD, found["words"].lower()))
        yield from ((value, False) for value in others)
        yield last, dollars_next


def _values(words: list[str]) -> list[int]:
    """The numbers in a run of number words. Usually it's one ("one hundred sixty" is 160,
    and so is "one sixty"), but "three one zero" is separate digits."""
    done: list[int] = []
    thousands = now = 0
    for word in words:
        if word == "thousand":
            thousands, now = max(now, 1) * 1000, 0
        elif word == "hundred":
            now = max(now, 1) * 100
        else:
            value = VALUES[word]
            fits_a_ten = now % 100 >= 20 and now % 10 == 0 and value < 10  # sixty + five
            if now % 100 == 0 or fits_a_ten:
                now += value
            elif now < 10 and value >= 10:  # "one sixty" means one hundred sixty
                now = now * 100 + value
            else:  # it can't be part of the same number, so a new one starts
                done.append(thousands + now)
                thousands, now = 0, value
    return [*done, thousands + now]
