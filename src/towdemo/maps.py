"""The map on a job card: what to draw, and the request that asks Google to draw it.

Google's Maps Static API draws a map as one picture. The page never talks to Google: it
asks our own server (/voice/api/map), and the Google key stays there. The map shows exactly
what was priced: a tow gets the route line get_quote saved with the price, a car at the
pickup, a checkered flag at the drop-off and a numbered pin at each stop. Roadside help gets
one car, where the car is.

Google fetches the car and the flag itself from our public site (web/img/), so they only
show up once they're published.
"""

import hashlib
from dataclasses import dataclass

from towdemo.address import PAGE
from towdemo.google import Params, Point
from towdemo.models import GetQuoteRequest, PriceBreakdown
from towdemo.quotes import is_tow, route_points

ICONS = f"{PAGE}/img"
CAR_ICON = f"{ICONS}/map-car.png?v=1"
FLAG_ICON = f"{ICONS}/map-flag.png?v=1"
"""Google remembers what it got from each address, even "nothing there". So after changing
a pin's picture, raise its number, and Google fetches the new one."""

SIZE = "480x300"
"""The map's size. `scale` 2 doubles its pixels, so it stays sharp on phone screens."""
STREET_ZOOM = "15"
"""How close the map is for roadside help, where there's no route to fit in."""
LINE_STYLE = "weight:5|color:0x1a73e8ff"


@dataclass(frozen=True)
class JobMap:
    """What one job's map shows."""

    points: tuple[Point, ...]
    """The pickup, any stops, then the drop-off. Only the pickup for roadside help."""
    line: tuple[Point, ...]
    """The route on the roads. Empty for roadside help."""

    @property
    def version(self) -> str:
        """A short fingerprint of the map. It goes in the picture's web address, so a new
        price for another trip gets a new picture, never the old one from the browser's
        memory."""
        return hashlib.sha256(repr((self.points, self.line)).encode()).hexdigest()[:12]


def job_map(trip: GetQuoteRequest | None, plan: PriceBreakdown | None) -> JobMap | None:
    """The map of a priced job, or None when there's nothing sure to draw: no price, a
    place without its map point, or a tow priced before route lines were saved."""
    if trip is None or plan is None:
        return None
    points = route_points(trip)
    if not is_tow(trip):
        points = points[:1]
    if not all(point.lat and point.lng for point in points):
        return None
    line = tuple(Point(lat, lng) for lat, lng in plan.route) if is_tow(trip) else ()
    if is_tow(trip) and len(line) < 2:
        return None
    return JobMap(tuple(points), line)


def picture_request(drawn: JobMap) -> Params:
    """The Maps Static API settings for this map (without the key, which GoogleMaps adds).
    `markers` comes once per pin, so this is a list of pairs, not a dict."""
    pickup, *others = drawn.points
    # A pin's tip is its bottom middle, where Google anchors a picture on its own.
    params = [
        ("size", SIZE),
        ("scale", "2"),
        ("language", "en"),
        ("region", "US"),
        ("markers", f"scale:2|icon:{CAR_ICON}|{_spot(pickup)}"),
    ]
    if not others:
        return [*params, ("center", _spot(pickup)), ("zoom", STREET_ZOOM)]
    *stops, dropoff = others
    for number, stop in enumerate(stops, start=1):
        params.append(("markers", f"size:mid|color:0x1a73e8|label:{number}|{_spot(stop)}"))
    params.append(("markers", f"scale:2|icon:{FLAG_ICON}|{_spot(dropoff)}"))
    params.append(("path", "|".join([LINE_STYLE, *map(_spot, drawn.line)])))
    return params


def _spot(point: Point) -> str:
    """A point the way Google reads it, to about a meter: "34.06123,-118.22123"."""
    return f"{point.lat:.5f},{point.lng:.5f}"
