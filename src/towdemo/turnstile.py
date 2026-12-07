"""Cloudflare Turnstile: the check that a visitor's browser belongs to a person.

The demo page runs Turnstile's widget, which gives the browser a one-time token. The
server sends that token, with our secret key, to Cloudflare's Siteverify service and
trusts only its answer: a token can be made up, expired or already used, and Siteverify
is the only one who knows. The answer must also name our own site, so a token from
another site's widget doesn't count.
"""

import asyncio
import logging

from towdemo.google import HttpClient

logger = logging.getLogger(__name__)

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
OUR_SITE = "demo.brunostuger.com"
LONGEST_TOKEN = 2048
"""Turnstile's tokens are at most 2,048 characters."""
VERIFY_SECONDS = 5.0
"""The longest we wait for Siteverify's answer."""


class RobotCheckDownError(Exception):
    """Siteverify didn't answer in time, or answered with an error."""


async def passed_robot_check(
    http: HttpClient, secret: str, token: str, address: str, site: str = OUR_SITE
) -> bool:
    """True if Siteverify says the token is good, fresh, unused and from our site.

    RobotCheckDownError when Siteverify can't be reached, so the visitor can be told to
    try again instead of being called a robot.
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
    passed = answer.get("success") is True and answer.get("hostname") == site
    if not passed:
        logger.info("Robot check refused: %s", answer.get("error-codes"))
    return passed
