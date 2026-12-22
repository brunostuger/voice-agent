"""Where Cloudflare starts: it hands every request to the FastAPI app in towdemo, and runs
the daily clean-up.

This file is kept tiny on purpose. All the logic is plain Python in
src/towdemo, so the same code could run on any Python server.
"""

import logging
import sys
from typing import Any

from workers import asgi

from towdemo.app import app
from towdemo.cleanup import clean_up
from towdemo.database import D1Database

# Logs go to normal output, so Cloudflare doesn't label every line as an error.
logging.basicConfig(
    level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout
)


# mypy can't follow a class that a function makes, so that one check is off here.
class Default(asgi.entrypoint(app)):  # type: ignore[misc]
    """asgi.entrypoint hands the requests to the app. This adds the daily clean-up."""

    async def scheduled(self, controller: Any, env: Any, ctx: Any) -> None:
        """Cloudflare calls this once a day, at the time set in wrangler.jsonc."""
        # self.env, like the requests use: the `env` handed in here can be empty.
        await clean_up(D1Database(self.env.DB))
