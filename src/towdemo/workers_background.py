"""Finishing work after the answer has gone out, with Cloudflare's `waitUntil`.

This file only works on Cloudflare (it needs the `workers` and `pyodide` modules, which
only exist there). The routes get it through `get_after_answering` in app.py, so the tests
can swap it for a fake. Cloudflare gives the work up to 30 seconds after the answer.
"""

import asyncio
from collections.abc import Coroutine
from typing import Any

from pyodide.ffi import create_proxy
from workers import wait_until


def run_after_answering(work: Coroutine[Any, Any, None]) -> None:
    """Starts the work and asks Cloudflare to keep going until it's done."""
    task = asyncio.ensure_future(work)
    # JavaScript waits for the task through a proxy, thrown away once the task is done.
    proxy = create_proxy(task)
    task.add_done_callback(lambda _: proxy.destroy())
    wait_until(proxy)
