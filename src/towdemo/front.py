"""The two addresses of the demo, in front of the same app.

- brunostuger.com/voice/...: the page and its requests. Cloudflare takes the page's files
  out of web/ by itself, and only what isn't a file (like /voice/api/board) comes here.
- demo.brunostuger.com/...: Twilio and ElevenLabs. The page's old links land here too, and
  are sent on to the new address.

On brunostuger.com, Cloudflare only hands this Worker addresses that start with /voice (the
route in wrangler.jsonc). Everything else there is the portfolio site.
"""

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from towdemo.address import FOLDER, PAGE
from towdemo.app import app

front = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@front.api_route("/", methods=["GET", "HEAD"])
async def old_page() -> RedirectResponse:
    """The page's old address. 302, not 301: browsers keep a 301 for good, and this address
    may get another use one day."""
    return RedirectResponse(PAGE, status_code=302)


front.mount(FOLDER, app)
front.mount("/", app)
