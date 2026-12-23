"""How big a request may be, checked while it's still coming in.

Cloudflare lets a request of up to 100 MB through, and its Python adapter puts all of it in
memory before the app runs. A Worker has 128 MB of memory for everyone it's serving at that
moment, so a few giant requests from a stranger could push a real caller out. So
src/entry.py reads the body through `pieces_up_to`, which stops at `LONGEST_REQUEST`.

The routes have their own, smaller limits (see `max_body_size` in app.py). Those only run
once the whole request is in memory, so they can't do this job.
"""

from collections.abc import AsyncIterator
from typing import Any

LONGEST_REQUEST = 1_000_000
"""The biggest request the server reads, in bytes. The biggest real one is ElevenLabs' report
after a call: about 110,000 for a 2-minute call, and a call lasts at most 5 minutes."""


class RequestTooBigError(Exception):
    """The request is bigger than `LONGEST_REQUEST`. The rest of it was never read."""


async def pieces_up_to(body: Any, longest: int = LONGEST_REQUEST) -> AsyncIterator[Any]:
    """The pieces of a request's body as they come in (`body` is JavaScript's
    ReadableStream). RequestTooBigError as soon as they add up to more than `longest`. What
    counts is what really came in, not the size the request says it has."""
    reader = body.getReader()
    size = 0
    while not (piece := await reader.read()).done:
        size += piece.value.byteLength
        if size > longest:
            await reader.cancel()
            raise RequestTooBigError
        yield piece.value
