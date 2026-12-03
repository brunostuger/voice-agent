"""Where Cloudflare starts: it hands every request to the FastAPI app in towdemo.

This file is kept tiny on purpose. All the logic is plain Python in
src/towdemo, so the same code could run on any Python server.
"""

import logging
import sys

from workers import asgi

from towdemo.app import app

# Logs go to normal output, so Cloudflare doesn't label every line as an error.
logging.basicConfig(
    level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout
)

Default = asgi.entrypoint(app)
