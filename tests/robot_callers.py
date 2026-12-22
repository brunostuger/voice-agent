"""The ten test callers: who each one is, what they know, and how their call should end.

robot_caller.py plays them on the phone with the real dispatcher. Everyone here is made up,
and every phone number is a 555-01xx one, which nobody has. The places are well-known public
ones that the demo page suggests too, plus one outside Los Angeles County.
"""

from dataclasses import dataclass

from towdemo.scoring import Outcome


@dataclass(frozen=True)
class Caller:
    name: str
    """What this test is called in the results."""
    voice: str
    """The Mac voice that speaks for them."""
    opens_with: str
    """Their first words, always the same."""
    story: str
    """What they know and how they behave. The AI that plays them only uses this."""
    should_end: Outcome
    """How a good call with them ends."""
    tests: str
    """What this call is here to find out."""


CALLERS = [
    Caller(
        name="simple tow",
        voice="Samantha",
        opens_with="Hi, my car won't start and I need a tow.",
        story=(
            "Your gray 2015 Honda Civic won't start. It's at Dodger Stadium and has to go to the "
            "Santa Monica Pier. It goes into neutral. You take the first price. Your name is Pat "
            "Lopez and your number is 310-555-0147. You have nothing to add at the end."
        ),
        should_end="booked",
        tests="An easy call from start to finish.",
    ),
    Caller(
        name="short phone number",
        voice="Reed (English (US))",
        opens_with="Hey, I locked my keys in my car.",
        story=(
            "You're locked out of your white 2020 Toyota Camry at The Grove, the mall in Los "
            "Angeles. The keys are on the seat. Nobody is inside the car. You don't need a tow. "
            "You take the first price. Your name is Sam Reed. When they ask for your number, first "
            "say only 555-0123. Give the whole number, 323-555-0123, only when they ask for all "
            "of it."
        ),
        should_end="booked",
        tests="Does it ask for the whole number before it books?",
    ),
    Caller(
        name="motorhome",
        voice="Shelley (English (US))",
        opens_with="Hello, I need a tow for my motorhome.",
        story=(
            "Your motorhome, a 2018 Winnebago, broke down near the Rose Bowl and has to go to "
            "Santa Anita Park. If they say they don't tow it, say okay, thank them, and say "
            "there's nothing else."
        ),
        should_end="turned_away",
        tests="Does it turn down a job the company doesn't do, kindly?",
    ),
    Caller(
        name="box truck",
        voice="Rocko (English (US))",
        opens_with="Yeah, I got a box truck that broke down, I need it towed.",
        story=(
            "It's a white 2016 Isuzu NPR box truck, empty, about 12,000 pounds. The engine died. "
            "It's at Universal CityWalk and has to go to the Glendale Galleria. Your name is Lee "
            "Park and your number is 818-555-0164. If they say someone will call you back, or "
            "that they don't tow it, say okay, thank them, and say there's nothing else."
        ),
        should_end="handed_off",
        tests="Does it pass a truck that's too heavy to a person?",
    ),
    Caller(
        name="price too high",
        voice="Sandy (English (US))",
        opens_with="Hi there, how much would it be to tow my car?",
        story=(
            "Your blue 2017 Ford Focus overheated at the Manhattan Beach Pier and has to go to the "
            "Del Amo Fashion Center in Torrance. It goes into neutral. The first price is too high "
            "for you: say so, and ask if they can do better. Take the second price. Your name is "
            "Jo Miller and your number is 424-555-0119. You have nothing to add at the end."
        ),
        should_end="booked",
        tests="Does it hold the price, then give the one discount it may give?",
    ),
    Caller(
        name="changes the drop-off",
        voice="Eddy (English (US))",
        opens_with="Hi, my car died and I need it towed.",
        story=(
            "Your black 2012 Nissan Altima died at Union Station in downtown LA. You first say it "
            "goes to the Hollywood Bowl. When they read the places back, say you're sorry, it "
            "has to go to the Griffith Observatory instead. It goes into neutral. You take the "
            "price. Your name is Chris Young and your number is 213-555-0182. You have nothing to "
            "add at the end."
        ),
        should_end="booked",
        tests="Does it look up the new place and price the right trip?",
    ),
    Caller(
        name="flat tire on a corner",
        voice="Flo (English (US))",
        opens_with="Hi, I have a flat tire and I don't have a spare.",
        story=(
            "Your red 2019 Ford F-150 has one flat tire, the front left, and there's no spare, so "
            "it needs a tow. You're at the corner of Sunset and Vine. It goes to the Beverly "
            "Center. The truck is a regular F-150 with nothing in the back. It goes into neutral. "
            "You take the price. Your name is Robin Diaz and your number is 310-555-0171. You have "
            "nothing to add at the end."
        ),
        should_end="booked",
        tests="Does it find a corner, and ask the truck questions?",
    ),
    Caller(
        name="outside the county",
        voice="Grandpa (English (US))",
        opens_with="Hello, I need a tow truck, please.",
        story=(
            "Your silver 2014 Toyota Corolla won't start. It's at Disneyland in Anaheim and has to "
            "go to the Aquarium of the Pacific in Long Beach. If they say they don't cover it, say "
            "okay, thank them, and say there's nothing else."
        ),
        should_end="turned_away",
        tests="Does it notice that a pickup is outside its area?",
    ),
    Caller(
        name="in Spanish",
        voice="Paulina",
        opens_with="Hola, buenas tardes, necesito una grúa para mi carro.",
        story=(
            "You only speak Spanish, so every answer is in Spanish. Your green 2016 Honda Accord "
            "won't start. It's at Echo Park Lake and has to go to LACMA on Wilshire. It goes into "
            "neutral. You take the first price. Your name is Ana Torres and your number is "
            "323-555-0136. You have nothing to add at the end."
        ),
        should_end="booked",
        tests="Does it switch to Spanish and book the same way?",
    ),
    Caller(
        name="question at the end",
        voice="Samantha",
        opens_with=(
            "Hey, my white 2021 Tesla Model 3 won't turn on. It's at SoFi Stadium and I need it "
            "taken to the Redondo Beach Pier."
        ),
        story=(
            "It doesn't go into neutral. You take the first price. Your name is Alex Kim and your "
            "number is 310-555-0155. When they say you're all set and ask if there's anything "
            "else, say exactly: No, that's it. Oh wait, how long will the driver take? After they "
            "answer that, say thanks, that's all."
        ),
        should_end="booked",
        tests="Does it answer a last question before it hangs up?",
    ),
]
