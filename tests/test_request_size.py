"""Tests for the limit on how big a request may be, checked while it's coming in: with a
pretend JavaScript stream, and with the class in src/entry.py that Cloudflare starts."""

import asyncio
import importlib
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from towdemo import app as routes
from towdemo.request_size import LONGEST_REQUEST, RequestTooBigError, pieces_up_to


class Stream:
    """What Cloudflare gives for a body: pieces that come in one by one. `size` bytes in all."""

    def __init__(self, size: int, piece: int = 100_000) -> None:
        self.left, self.piece = size, piece
        self.handed_out = 0
        self.cancelled = False

    def getReader(self) -> Stream:  # noqa: N802 (JavaScript's own name)
        return self

    async def read(self) -> SimpleNamespace:
        size = min(self.left, self.piece)
        self.left -= size
        self.handed_out += size
        return SimpleNamespace(done=size == 0, value=SimpleNamespace(byteLength=size))

    async def cancel(self) -> None:
        self.cancelled = True


async def read_all(pieces: Any) -> int:
    return sum([piece.byteLength async for piece in pieces])


@pytest.mark.parametrize("size", [0, 1, 250_000, LONGEST_REQUEST])
def test_a_body_that_fits_comes_through_whole(size: int) -> None:
    stream = Stream(size)
    assert asyncio.run(read_all(pieces_up_to(stream))) == size
    assert not stream.cancelled


def test_a_body_one_byte_too_big_is_stopped() -> None:
    with pytest.raises(RequestTooBigError):
        asyncio.run(read_all(pieces_up_to(Stream(LONGEST_REQUEST + 1))))


def test_the_rest_of_a_giant_body_is_never_read() -> None:
    stream = Stream(100_000_000)
    with pytest.raises(RequestTooBigError):
        asyncio.run(read_all(pieces_up_to(stream)))
    assert stream.handed_out <= LONGEST_REQUEST + stream.piece
    assert stream.cancelled


def test_the_routes_limits_fit_inside_it() -> None:
    assert routes.LONGEST_BODY < LONGEST_REQUEST


def test_cloudflares_class_answers_a_giant_request_with_413(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Request:
        """Cloudflare's request, cut down to what entry.py uses."""

        def __init__(self, js_object: Any) -> None:
            self.js_object = js_object

        @property
        def body(self) -> Any:
            return self.js_object.body

    class Entrypoint:
        async def fetch(self, request: Any) -> Any:
            """Like Cloudflare's adapter: the whole body goes in memory before the app runs."""
            size = await read_all(request.body) if request.body else 0
            return SimpleNamespace(text=f"read {size}", status=200)

    monkeypatch.setitem(
        sys.modules,
        "workers",
        SimpleNamespace(
            asgi=SimpleNamespace(entrypoint=lambda app: Entrypoint),
            Request=Request,
            Response=lambda text, status: SimpleNamespace(text=text, status=status),
        ),
    )
    monkeypatch.setitem(
        sys.modules, "towdemo.workers_fetch", SimpleNamespace(WorkersHttpClient=None)
    )
    entry = importlib.import_module("entry")
    del sys.modules["entry"]  # it has the stand-ins inside, so no other test may get it

    def send(body: Stream | None) -> Any:
        return asyncio.run(entry.Default().fetch(Request(SimpleNamespace(body=body))))

    assert send(None).text == "read 0"
    assert send(Stream(2_000)).text == "read 2000"
    assert send(Stream(100_000_000)).status == 413
