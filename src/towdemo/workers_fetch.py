"""How the Worker calls other web services, like Google: Cloudflare's own `fetch`.

This file only works on Cloudflare (it needs the `workers` module, which only
exists there). The rest of the code talks to `HttpClient` in google.py
instead, so the tests can hand it a fake that never touches the internet.
"""

import json
from typing import Any
from urllib.parse import urlencode

from workers import fetch

from towdemo.address import PAGE
from towdemo.google import HttpError, JsonObject, Params, Picture

# Cloudflare's own security screen turns away Python's default user agent,
# so every request says plainly what it is.
USER_AGENT = f"brunostuger-demo/1.0 (+{PAGE})"


class WorkersHttpClient:
    """Sends requests with Cloudflare's `fetch` and reads the answer (JSON, plain text or a
    picture)."""

    async def get_json(
        self, url: str, params: dict[str, str], headers: dict[str, str] | None = None
    ) -> JsonObject:
        return await self._send(f"{url}?{urlencode(params)}", method="GET", headers=headers or {})

    async def post_json(self, url: str, body: JsonObject, headers: dict[str, str]) -> JsonObject:
        return await self._send(
            url,
            method="POST",
            headers={"content-type": "application/json", **headers},
            body=json.dumps(body),
        )

    async def post_text(self, url: str, body: JsonObject, headers: dict[str, str]) -> str:
        """A POST with a JSON body whose answer is text, like the XML instructions ElevenLabs
        gives for a phone call."""
        return await self._text(
            url,
            method="POST",
            headers={"content-type": "application/json", **headers},
            body=json.dumps(body),
        )

    async def get_picture(self, url: str, params: Params) -> Picture:
        """A map from Google, with its warning header (see `Picture`)."""
        response = await fetch(f"{url}?{urlencode(params)}", headers={"user-agent": USER_AGENT})
        if response.status != 200:
            raise HttpError(response.status, (await response.text())[:300])
        return Picture(
            content=await response.bytes(),
            kind=response.headers.get("content-type") or "",
            warning=response.headers.get("x-staticmap-api-warning") or "",
        )

    async def _text(
        self, url: str, method: str, headers: dict[str, str], body: str | None = None
    ) -> str:
        options: dict[str, Any] = {
            "method": method,
            "headers": {"user-agent": USER_AGENT, **headers},
        }
        if body is not None:
            options["body"] = body
        response = await fetch(url, **options)
        text = await response.text()
        if response.status != 200:
            raise HttpError(response.status, text[:300])
        return str(text)

    async def _send(
        self, url: str, method: str, headers: dict[str, str], body: str | None = None
    ) -> JsonObject:
        text = await self._text(url, method, headers, body)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise HttpError(200, "the answer was not JSON") from error
        if not isinstance(data, dict):
            raise HttpError(200, "the answer was not a JSON object")
        return data
