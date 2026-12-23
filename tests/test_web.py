"""The demo page (web/) and how it fits the server.

The page's own logic is tested with Node (tests/web/). These tests check what ties the
page to the rest of the repo: every route the page calls exists with the right method,
every field it reads is in the server's answers, Cloudflare serves the folder with strict
security headers, the READMEs stay off the live site, and the copied libraries are exactly
the files the vendor README names.
"""

import hashlib
import json
import re
from pathlib import Path

from fastapi.routing import APIRoute

from towdemo import address, board, maps, phone
from towdemo.app import TOO_MANY_CODES, app
from towdemo.models import (
    BoardAnswer,
    CallCard,
    CallReview,
    CodeAnswer,
    Fact,
    JobCard,
    MapPicture,
    PriceLine,
    ScoreReason,
    SessionAnswer,
    TextMessage,
    TokenAnswer,
)
from towdemo.visitors import LIMITS

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"


def read(name: str) -> str:
    return (WEB / name).read_text()


def routes() -> set[tuple[str, str]]:
    found = set()
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in route.methods or ():
                found.add((method, route.path))
    return found


def test_every_route_the_page_calls_exists() -> None:
    page = read("app.js") + read("watcher.js")
    calls = set(re.findall(r'ask\("(GET|POST)", "(/[a-z/_-]+)"', page))
    assert calls == {
        ("GET", "/api/board"),
        ("POST", "/api/session"),
        ("POST", "/api/token"),
        ("POST", "/api/code"),
    }
    assert calls <= routes()


def test_the_page_reads_only_fields_the_server_sends() -> None:
    logic = read("logic.js") + read("app.js") + read("watcher.js") + read("robot.js")
    answers = {
        *SessionAnswer.model_fields,
        *TokenAnswer.model_fields,
        *CodeAnswer.model_fields,
        *BoardAnswer.model_fields,
        *CallCard.model_fields,
        *JobCard.model_fields,
        *TextMessage.model_fields,
        *CallReview.model_fields,
    }
    # Every snake_case name the page reads from an answer (answer.x, job.x, call.x, ...),
    # digits included, like phone_last4.
    reads = r"\b(?:answer|job|call|item|data|message|review)\??\.([a-z]+(?:_[a-z0-9]+)+)"
    read_fields = set(re.findall(reads, logic))
    assert read_fields, "the page should read some answer fields"
    assert read_fields <= answers, read_fields - answers
    # And the ones the call can't start without, and the phone code's.
    assert {"conversation_token", "dynamic_variables", "start_procedure_ids"} <= read_fields
    assert {"seconds_left", "phone_number"} <= read_fields
    # And the job details' (a misspelled one would quietly show nothing).
    assert {"price_lines", "billed_miles", "trip_miles", "phone_last4", "to_last4"} <= read_fields
    assert {"text_message", "no_price"} <= read_fields
    # And the score's.
    assert {"no_score", "cost_cents"} <= read_fields
    assert "call?.review" in logic and "review" in CallCard.model_fields
    for name in ("score", "reasons", "seconds"):
        assert f"review.{name}" in logic and name in CallReview.model_fields, name
    for name in ("points", "text", "quote"):
        assert f"reason.{name}" in logic and name in ScoreReason.model_fields, name
    # One-word names the pattern can't see: each one the page reads must be one the server sends.
    for name in ("customer", "noted", "handoff", "stops", "status", "service", "pickup"):
        assert f"job.{name}" in logic and name in JobCard.model_fields, name
    assert set(Fact.model_fields) == {"label", "text"}
    assert "fact.label" in logic and "fact.text" in logic
    assert set(PriceLine.model_fields) == {"label", "cents"}
    assert "line.label" in logic and "line.cents" in logic
    assert "text" in TextMessage.model_fields and "message.text" in logic
    # The map comes from our own server, at the address the board gives.
    assert set(MapPicture.model_fields) == {"url", "has_route"} and "map" in JobCard.model_fields
    assert "job.map?.url" in logic and "job.map.has_route" in logic
    assert f'"{address.FOLDER}/api/map?"' in logic and ("GET", "/api/map") in routes()
    # The page's words for a job with no reason given are the server's, letter for letter.
    assert f'const NO_PRICE = "{board.NO_PRICE}";' in logic
    # Short names the pattern above can't tell from other words: the code and the call's way.
    assert "answer?.code" in logic and 'call?.way === "phone"' in logic


NUMBER_SHAPE = r"^\([2-9][0-9]{2}\) [0-9]{3}-[0-9]{4}$"
"""The shape of number the page accepts from /api/code, written the same in JavaScript."""


def test_the_page_reads_the_phone_code_the_way_the_server_writes_it() -> None:
    logic = read("logic.js")
    assert f"/{NUMBER_SHAPE}/.test(number)" in logic
    assert re.fullmatch(NUMBER_SHAPE, phone.DEMO_NUMBER_SHOWN)
    # The tap-to-call link is "tel:+1" and the shown number's digits: the number Twilio answers.
    assert 'tel: `tel:+1${number.replace(/[^0-9]/g, "")}`' in logic
    assert "+1" + re.sub(r"[^0-9]", "", phone.DEMO_NUMBER_SHOWN) == phone.DEMO_NUMBER
    # The words for "too many codes" are the server's, letter for letter.
    assert f'TOO_MANY_CODES = "{TOO_MANY_CODES}";' in logic


def test_the_page_shows_the_servers_own_limits() -> None:
    logic = read("logic.js")
    per_visitor = re.search(r"CALLS_PER_VISITOR = (\d+);", logic)
    per_day = re.search(r"DEMO_CALLS_PER_DAY = (\d+);", logic)
    assert per_visitor is not None and per_day is not None
    assert int(per_visitor.group(1)) == LIMITS.per_visitor
    assert int(per_day.group(1)) == LIMITS.per_day
    # The page's 5-minute clock: a call counts as its longest length until the real one is known.
    longest = re.search(r"LONGEST_CALL_SECONDS = (\d+);", logic)
    assert longest is not None
    assert int(longest.group(1)) == LIMITS.minutes_per_call * 60


def test_the_page_sends_the_robot_check_with_the_right_action() -> None:
    app_js = read("app.js")
    assert 'new RobotCheck("visit", robotOptions)' in app_js
    assert 'new RobotCheck("call", robotOptions)' in app_js
    assert "action: this.action" in read("robot.js")
    assert '"/api/session", { turnstile_token: token }' in app_js
    assert '"/api/token", { turnstile_token: token }' in app_js


def test_the_robot_checks_site_key_is_filled_in() -> None:
    key = re.search(r'TURNSTILE_SITE_KEY = "([^"]*)"', read("app.js"))
    assert key is not None
    assert re.fullmatch(r"0x[0-9A-Za-z_-]{10,40}", key.group(1)), "a Turnstile site key"


def test_every_file_the_page_loads_is_in_the_folder() -> None:
    html = read("index.html")
    app_js = read("app.js")
    css = read("style.css")
    addresses = re.findall(r'(?:href|src)="(/[^"]+)"', html) + re.findall(r'url\("([^"]+)"\)', css)
    # Cloudflare serves web/ from the page's folder, so every address starts with it.
    assert all(path.startswith(f"{address.FOLDER}/") for path in addresses), addresses
    files = (
        [path.removeprefix(f"{address.FOLDER}/") for path in addresses]
        + re.findall(r"`\$\{FOLDER\}/([^`]+)`", app_js)
        + re.findall(r'from "\./([^"]+)"', app_js)
    )
    assert len(files) >= 10
    for name in files:
        assert (WEB / name).is_file(), name
    # An address without the folder would ask the portfolio site for the file, and get a 404.
    for name in ("app.js", "logic.js", "robot.js", "watcher.js"):
        assert not re.search(r"[\"'`]/(?:vendor|img|fonts)/", read(name)), name


def test_cloudflare_starts_with_both_addresses() -> None:
    # The app alone (without front.py) knows nothing about the page's folder.
    entry = (ROOT / "src" / "entry.py").read_text()
    assert "asgi.entrypoint(front)" in entry


def test_the_pins_google_fetches_are_in_the_folder() -> None:
    for icon in (maps.CAR_ICON, maps.FLAG_ICON):
        assert icon.startswith(f"{address.PAGE}/")
        path, _, version = icon.removeprefix(f"{address.PAGE}/").partition("?")
        assert re.fullmatch(r"v=\d+", version)  # see maps.py: Google remembers old pictures
        data = (WEB / path).read_bytes()
        assert data.startswith(b"\x89PNG")
        # The width and height, from the PNG's first bytes: Google takes 4,096 pixels at most.
        width, height = (int.from_bytes(data[start : start + 4]) for start in (16, 20))
        assert width * height <= 4_096


def test_the_page_the_server_and_cloudflare_agree_on_the_address() -> None:
    text = (ROOT / "wrangler.jsonc").read_text()
    settings = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE))
    assert settings["assets"] == {"directory": "./web", "base_path": address.FOLDER}
    # Only the page's folder on the portfolio site, never the whole site.
    assert settings["routes"] == [
        {"pattern": f"{address.SITE}{address.FOLDER}*", "zone_name": address.SITE},
        {"pattern": address.BACK_DOOR.removeprefix("https://"), "custom_domain": True},
    ]
    app_js = read("app.js")
    assert f'const FOLDER = "{address.FOLDER}";' in app_js
    assert "fetch(FOLDER + path," in app_js
    assert f"Allow cookies for {address.SITE}," in app_js


def test_cloudflare_keeps_no_visitors_address_in_its_logs() -> None:
    # Its log of each request holds the visitor's internet address. Our own lines never do.
    text = (ROOT / "wrangler.jsonc").read_text()
    settings = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE))
    assert settings["observability"]["logs"] == {"enabled": True, "invocation_logs": False}
    assert settings["observability"]["traces"] == {"enabled": False}


def test_no_file_in_the_folder_could_hide_a_server_route() -> None:
    # Cloudflare serves health.html at /health too, so a name counts without ".html".
    names = {path.relative_to(WEB).parts[0].removesuffix(".html") for path in WEB.rglob("*")}
    for route in ("api", "agent", "after-call", "health", "twilio"):
        assert route not in names


def test_the_readmes_stay_off_the_live_site() -> None:
    hidden = read(".assetsignore").splitlines()
    assert "README.md" in hidden
    assert ".assetsignore" in hidden


def headers() -> dict[str, str]:
    found = {}
    for line in read("_headers").splitlines():
        if line.startswith("  ") and ":" in line:
            name, value = line.strip().split(":", 1)
            found[name] = value.strip()
    return found


def test_the_security_headers_are_strict() -> None:
    lines = [line for line in read("_headers").splitlines() if line and not line.startswith("#")]
    assert lines[0] == "/*", "the headers cover every file"
    policy = dict(
        (part.split()[0], part.split()[1:])
        for part in headers()["Content-Security-Policy"].split(";")
        if part.strip()
    )
    assert policy["default-src"] == ["'self'"]
    assert policy["script-src"] == [
        "'self'",
        "https://challenges.cloudflare.com",
        "https://static.cloudflareinsights.com",
    ]
    assert policy["frame-src"] == ["https://challenges.cloudflare.com"]
    assert policy["connect-src"] == [
        "'self'",
        "https://*.elevenlabs.io",
        "wss://*.elevenlabs.io",
        "https://cloudflareinsights.com",
    ]
    assert policy["frame-ancestors"] == ["'none'"]
    assert policy["object-src"] == ["'none'"]
    assert policy["base-uri"] == ["'none'"]
    everything = " ".join(word for words in policy.values() for word in words)
    assert "unsafe" not in everything
    assert "*" not in everything.replace("*.elevenlabs.io", "")
    assert headers()["Permissions-Policy"] == "microphone=(self), camera=(), geolocation=()"
    assert headers()["X-Content-Type-Options"] == "nosniff"
    assert headers()["Cross-Origin-Opener-Policy"] == "same-origin"


def test_the_page_never_puts_text_in_as_html() -> None:
    for name in ("app.js", "logic.js", "robot.js", "watcher.js"):
        text = read(name)
        risky_words = (
            "innerHTML",
            "dangerouslySetInnerHTML",
            "insertAdjacentHTML",
            "outerHTML",
            "eval(",
            "new Function",
        )
        for risky in risky_words:
            assert risky not in text, f"{risky} in {name}"


def test_the_copied_libraries_are_the_files_the_vendor_readme_names() -> None:
    readme = (WEB / "vendor" / "README.md").read_text()
    row = r"^\| `([a-zA-Z-]+\.js)` \|[^\n]*SHA-256 `([0-9a-f]{64})`"
    named = dict(re.findall(row, readme, re.MULTILINE))
    files = {path.name for path in (WEB / "vendor").glob("*.js")}
    assert set(named) == files
    for name, digest in named.items():
        # The first line is our note saying what the file is; the rest is the published file.
        note, published = (WEB / "vendor" / name).read_bytes().split(b"\n", 1)
        assert note.startswith(b"// ") and b"unchanged below this line" in note, name
        assert hashlib.sha256(published).hexdigest() == digest, name
