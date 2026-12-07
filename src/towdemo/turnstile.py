"""Cloudflare Turnstile: the check that a visitor's browser belongs to a person.

The demo page runs Turnstile's widget, which gives the browser a one-time token. The
server sends that token, with our secret key, to Cloudflare's Siteverify service and
trusts only its answer: a token can be made up, expired or already used, and Siteverify
is the only one who knows. The answer must also name our own site, so a token from
another site's widget doesn't count, and the action the page made the token for
("visit" or "call"), so a token made to open a visit can't start a call.
"""

import asyncio
import logging

from towdemo.google import HttpClient

logger = logging.getLogger(__name__)

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
OUR_SITE = "demo.brunostuger.com"
VISIT, CALL = "visit", "call"
"""The robot check's actions: opening the demo page, and starting a call."""
LONGEST_TOKEN = 2048
"""Turnstile's tokens are at most 2,048 characters."""
VERIFY_SECONDS = 5.0
"""The longest we wait for Siteverify's answer."""

OUR_FAULT = {
    "missing-input-secret",
    "invalid-input-secret",
    "invalid-parsed-secret",
    "invalid-widget-id",
    "bad-request",
    "internal-error",
}
"""Siteverify's error codes that mean our secret or our request is wrong, or Cloudflare had
a problem, never that the visitor is a robot."""


class RobotCheckDownError(Exception):
    """Siteverify didn't answer in time, answered with an error, or can't check tokens
    (our secret is wrong, or Cloudflare had a problem)."""


async def passed_robot_check(
    http: HttpClient, secret: str, token: str, address: str, action: str, site: str = OUR_SITE
) -> bool:
    """True if Siteverify says the token is good, fresh, unused, from our site, and made
    for this `action` (the page names what each token is for: "visit" or "call"), so a
    token made for one thing can't be spent on another.

    RobotCheckDownError when Siteverify can't be reached or can't check tokens, so the
    visitor can be told to try again instead of being called a robot.
    """
    if not token or len(token) > LONGEST_TOKEN:
        return False
    try:
        async with asyncio.timeout(VERIFY_SECONDS):
            answer = await http.post_json(
                SITEVERIFY_URL,
                {"secret": secret, "response": token, "remoteip": address},
                headers={},
            )
    except Exception as error:
        # A dropped connection on Cloudflare is a JavaScript error, so every kind counts here.
        logger.warning("Siteverify failed: %s", type(error).__name__)
        raise RobotCheckDownError from error
    passed = (
        answer.get("success") is True
        and answer.get("hostname") == site
        and answer.get("action") == action
    )
    if not passed:
        codes = answer.get("error-codes")
        if isinstance(codes, list) and OUR_FAULT.intersection(map(str, codes)):
            logger.error("Siteverify can't check tokens: %s", codes)
            raise RobotCheckDownError(f"Siteverify said {codes}")
        logger.info("Robot check refused: %s", codes)
    return passed
