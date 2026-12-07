"""How the Worker calls other web services, like Google: Cloudflare's own `fetch`.

This file only works on Cloudflare (it needs the `workers` module, which only
exists there). The rest of the code talks to `HttpClient` in google.py
instead, so the tests can hand it a fake that never touches the internet.
"""

import json
from typing import Any
from urllib.parse import urlencode

from workers import fetch

from towdemo.google import HttpError, JsonObject

# Cloudflare's own security screen turns away Python's default user agent,
# so every request says plainly what it is.
USER_AGENT = "brunostuger-demo/1.0 (+https://demo.brunostuger.com)"


class WorkersHttpClient:
    """Sends requests with Cloudflare's `fetch` and reads the JSON answer."""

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

    async def _send(
        self, url: str, method: str, headers: dict[str, str], body: str | None = None
    ) -> JsonObject:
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
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise HttpError(response.status, "the answer was not JSON") from error
        if not isinstance(data, dict):
            raise HttpError(response.status, "the answer was not a JSON object")
        return data
