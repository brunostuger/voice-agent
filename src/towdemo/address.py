"""Where the demo lives on the web, in one place.

Visitors open it at brunostuger.com/voice, a folder of the portfolio site, so more demos
can sit next to it. Twilio and ElevenLabs send their requests to a second address that no
visitor needs, like a back door for deliveries.
"""

SITE = "brunostuger.com"
"""The site the page is on. The robot check must say it ran here (see turnstile.py)."""

FOLDER = "/voice"
"""The page's folder on that site. wrangler.jsonc (`base_path` and the route), the page's
files in web/ and this must say the same; tests/test_web.py checks it."""

PAGE = f"https://{SITE}{FOLDER}"

SPOKEN = "bruno stuger dot com, slash voice"
"""The page's address, written so a voice says it clearly."""

BACK_DOOR = "https://demo.brunostuger.com"
"""Where Twilio and ElevenLabs send their requests. The page used to live here too, so a
visitor who opens it is sent on to PAGE (see front.py)."""
