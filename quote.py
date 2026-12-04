"""Prints a Bruno's Towing price, the same way the voice agent's get_quote works it out.

Anyone can run it after downloading the code. It needs no accounts, keys or internet:
you give the miles yourself instead of asking Google.

    uv run quote.py tow --miles 12.4
    uv run quote.py tow --miles 30 --pickup-or-van --accident --night
    uv run quote.py jump-start --night
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from towdemo.pricing import PRICES, Job, Service, discount, dollars, price

SERVICES: dict[str, Service] = {
    "tow": "Tow",
    "accident": "Accident",
    "winch-out": "Winch Out",
    "tire": "Tire Service",
    "fuel": "Fuel Delivery",
    "lock-out": "Lock-Out",
    "jump-start": "Jump Start",
}
METERS_PER_MILE = 1609.344


def main(arguments: list[str] | None = None) -> None:
    options = _parser().parse_args(arguments)
    service = SERVICES[options.service]
    if service in ("Tow", "Accident") and options.miles is None:
        sys.exit("A tow needs its length: add --miles, for example --miles 12.4")
    job = Job(
        service=service,
        meters=round((options.miles or 0) * METERS_PER_MILE),
        size="pickup_or_van"
        if options.pickup_or_van
        else ("motorcycle" if options.motorcycle else "car"),
        accident=options.accident,
        winching=options.stuck,
        no_neutral=options.no_neutral,
        loaded=options.loaded,
        after_hours=options.night,
        storage_days=options.storage_days,
    )
    quote = price(job)
    off = discount(quote.total)
    width = max(len(line.label) for line in quote.lines) + 4

    print("Bruno's Towing (a made-up company, made-up prices)")
    if quote.miles:
        print(f"Trip: {options.miles:g} miles, billed as {quote.miles}")
    print()
    for line in quote.lines:
        print(f"  {line.label:<{width}}{dollars(line.cents):>8}")
    print(f"  {'Total':<{width}}{dollars(quote.total):>8}")
    print()
    print(
        f"With the one-time {PRICES.discount_percent}% discount (rounded down to whole "
        f"dollars): {dollars(quote.total - off)} ({dollars(off)} off)"
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="uv run quote.py",
        description="Prints a Bruno's Towing price. No accounts or internet needed.",
    )
    parser.add_argument("service", choices=SERVICES, help="what the caller needs")
    parser.add_argument("--miles", type=float, help="driving miles from pickup to drop-off")
    size = parser.add_mutually_exclusive_group()
    size.add_argument("--pickup-or-van", action="store_true", help="a pickup truck or a van")
    size.add_argument("--motorcycle", action="store_true", help="a motorcycle or scooter")
    parser.add_argument("--accident", action="store_true", help="it was in a crash")
    parser.add_argument("--stuck", action="store_true", help="it must be winched out first")
    parser.add_argument("--no-neutral", action="store_true", help="it won't go into neutral")
    parser.add_argument("--loaded", action="store_true", help="it's carrying a load")
    parser.add_argument("--night", action="store_true", help="8 pm to 6 am, or a weekend")
    parser.add_argument("--storage-days", type=int, default=0, help="days kept at our yard")
    return parser


if __name__ == "__main__":
    main()
