"""Bruno's Towing's price list and the quote engine. Every price here is made up.

Money is always a whole number of cents (an `int`), never a decimal: $185 is 18500.
Decimals can't hold most cents exactly (0.1 + 0.2 is 0.30000000000000004 in Python),
and a price that is off by a fraction of a cent is still wrong. Whole cents add up
exactly, every time.

How a price is built:
- A tow: the hook-up fee covers the first few miles, then every started mile costs
  the same. Extras add a fixed amount each: a pickup or van, a motorcycle, a crash,
  winching it out, a car that won't go into neutral, a loaded truck, nights and
  weekends, and storage days at our yard.
- Roadside help (jump start, lock-out, tire change, fuel, pulling a stuck car out):
  one flat price, plus the same night and weekend extra.
- The discount: a set share of the total, rounded down to whole dollars. It's given
  once per call (see quotes.py).
"""

from dataclasses import dataclass, field
from typing import Literal

type Cents = int

Service = Literal[
    "Tow", "Accident", "Winch Out", "Tire Service", "Fuel Delivery", "Lock-Out", "Jump Start"
]
TOW_SERVICES: tuple[Service, ...] = ("Tow", "Accident")
VehicleSize = Literal["car", "pickup_or_van", "motorcycle"]

METERS_PER_MILE_TIMES_1000 = 1_609_344
"""A mile is 1,609.344 meters. Kept as a whole number (times 1,000) to stay out of decimals."""


@dataclass(frozen=True)
class PriceList:
    """Bruno's Towing's made-up prices, in cents."""

    hook_up: Cents = 95_00
    included_miles: int = 5
    per_mile: Cents = 5_00
    pickup_or_van: Cents = 25_00
    motorcycle: Cents = 20_00
    accident: Cents = 40_00
    winching: Cents = 60_00
    no_neutral: Cents = 30_00
    loaded: Cents = 25_00
    after_hours: Cents = 25_00
    """Nights (8 pm to 6 am, Los Angeles time) and all of Saturday and Sunday."""
    storage_per_day: Cents = 50_00
    roadside: dict[Service, Cents] = field(
        default_factory=lambda: {
            "Jump Start": 65_00,
            "Lock-Out": 65_00,
            "Tire Service": 75_00,
            "Fuel Delivery": 70_00,
            "Winch Out": 95_00,
        }
    )
    discount_percent: int = 10


PRICES = PriceList()


@dataclass(frozen=True)
class Job:
    """Everything a price depends on, already checked."""

    service: Service
    meters: int = 0
    """The driving distance of a tow, from Google Routes. Unused for roadside help."""
    size: VehicleSize = "car"
    accident: bool = False
    winching: bool = False
    no_neutral: bool = False
    loaded: bool = False
    after_hours: bool = False
    storage_days: int = 0


@dataclass(frozen=True)
class Line:
    """One line of the price breakdown, like "8 more miles at $5 a mile: $40"."""

    label: str
    cents: Cents


@dataclass(frozen=True)
class Quote:
    lines: tuple[Line, ...]
    miles: int = 0

    @property
    def total(self) -> Cents:
        return sum(line.cents for line in self.lines)


def billed_miles(meters: int) -> int:
    """Every started mile counts: 1 meter is 1 mile, 1,610 meters are 2 miles.

    Whole-number division rounded up (`-(-a // b)`), so no decimals get in.
    """
    if meters <= 0:
        return 0
    return -(-meters * 1000 // METERS_PER_MILE_TIMES_1000)


def price(job: Job, prices: PriceList = PRICES) -> Quote:
    """Works out the price of one job, line by line."""
    if job.service in prices.roadside:
        lines = [Line(job.service, prices.roadside[job.service])]
        if job.after_hours:
            lines.append(Line("Night or weekend", prices.after_hours))
        return Quote(tuple(lines))

    miles = billed_miles(job.meters)
    lines = [Line(f"Tow, first {prices.included_miles} miles included", prices.hook_up)]
    extra_miles = max(0, miles - prices.included_miles)
    if extra_miles:
        lines.append(
            Line(
                f"{extra_miles} more {_miles(extra_miles)} at {dollars(prices.per_mile)} a mile",
                extra_miles * prices.per_mile,
            )
        )
    extras: list[tuple[bool, str, Cents]] = [
        (job.size == "pickup_or_van", "Pickup or van", prices.pickup_or_van),
        (job.size == "motorcycle", "Motorcycle", prices.motorcycle),
        (job.accident or job.service == "Accident", "Accident", prices.accident),
        (job.winching, "Winching it out first", prices.winching),
        (job.no_neutral, "Doesn't go into neutral (wheel dollies)", prices.no_neutral),
        (job.loaded, "Carrying a load", prices.loaded),
        (job.after_hours, "Night or weekend", prices.after_hours),
    ]
    lines += [Line(label, cents) for applies, label, cents in extras if applies]
    if job.storage_days > 0:
        days = job.storage_days
        label = f"Storage, {days} {'day' if days == 1 else 'days'}"
        lines.append(
            Line(f"{label} at {dollars(prices.storage_per_day)}", days * prices.storage_per_day)
        )
    return Quote(tuple(lines), miles)


def discount(total: Cents, prices: PriceList = PRICES) -> Cents:
    """The one-time discount: a share of the total, rounded down to whole dollars.

    Rounded down, so it never takes off more than the set share: 10% of $185 is $18.50,
    so $18 comes off.
    """
    if total <= 0:
        return 0
    share = total * prices.discount_percent // 100
    return share // 100 * 100


def dollars(cents: Cents) -> str:
    """How a price is written for the dispatcher to say: 18500 -> '$185', 18550 -> '$185.50'."""
    sign = "-" if cents < 0 else ""
    whole, rest = divmod(abs(cents), 100)
    return f"{sign}${whole:,}" if rest == 0 else f"{sign}${whole:,}.{rest:02d}"


def _miles(count: int) -> str:
    return "mile" if count == 1 else "miles"
