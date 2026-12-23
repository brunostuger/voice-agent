"""Where Cloudflare starts: it hands every request to the FastAPI app in towdemo, and runs
the jobs on a timer: the sweep for calls that still need a review, and the daily clean-up.

This file is kept tiny on purpose. All the logic is plain Python in
src/towdemo, so the same code could run on any Python server.
"""

import logging
import sys
from typing import Any

from workers import Request, Response, asgi

from towdemo.after_call import setup_from, sweep
from towdemo.cleanup import clean_up
from towdemo.database import D1Database
from towdemo.front import front
from towdemo.request_size import RequestTooBigError, pieces_up_to
from towdemo.workers_fetch import WorkersHttpClient

# Logs go to normal output, so Cloudflare doesn't label every line as an error.
logging.basicConfig(
    level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout
)


CLEAN_UP_TIME = "0 10 * * *"
"""The timer that runs the clean-up. Every other one in wrangler.jsonc runs the sweep."""


class SizedRequest(Request):
    """A request whose body stops coming in once it's too big (see request_size.py)."""

    @property
    def body(self) -> Any:
        body = super().body
        return pieces_up_to(body) if body else None


# mypy can't follow a class that a function makes, so that one check is off here.
class Default(asgi.entrypoint(front)):  # type: ignore[misc]
    """asgi.entrypoint hands the requests to the app. This adds the size limit and the jobs
    on a timer."""

    async def fetch(self, request: Request) -> Any:
        try:
            return await super().fetch(SizedRequest(request.js_object))
        except RequestTooBigError:
            return Response("Too big", status=413)

    async def scheduled(self, controller: Any, env: Any, ctx: Any) -> None:
        """Cloudflare calls this at each time set in wrangler.jsonc, and says which one."""
        # self.env, like the requests use: the `env` handed in here can be empty.
        database = D1Database(self.env.DB)
        if controller.cron == CLEAN_UP_TIME:
            await clean_up(database)
        else:
            await sweep(database, WorkersHttpClient(), setup_from(self.env))
