"""Tests for the demo's two addresses (front.py): the page's folder, the back door that
Twilio and ElevenLabs use, and the page's old address."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from sqlite_d1 import SqliteD1
from test_after_call import FakeWeb
from test_app import FakeEnv
from towdemo import address, phone
from towdemo.app import (
    LONGEST_BODY,
    app,
    get_after_answering,
    get_database,
    get_env,
    get_review_http,
)
from towdemo.database import D1Database
from towdemo.front import front

FOLDER = address.FOLDER


@pytest.fixture
def client() -> Iterator[TestClient]:
    database = D1Database(SqliteD1())
    app.dependency_overrides[get_env] = lambda: FakeEnv()
    app.dependency_overrides[get_database] = lambda: database
    app.dependency_overrides[get_review_http] = FakeWeb
    app.dependency_overrides[get_after_answering] = lambda: lambda work: work.close()
    yield TestClient(front, follow_redirects=False)
    app.dependency_overrides.clear()


def signed_call(client: TestClient, path: str, signed_for: str) -> int:
    """The answer to a phone request at `path` that Twilio signed for the address `signed_for`."""
    fields = {
        "AccountSid": FakeEnv.TWILIO_ACCOUNT_SID,
        "CallSid": "CA" + "2" * 32,
        "From": "+14245550100",
        "To": phone.DEMO_NUMBER,
    }
    signature = phone.twilio_signature(signed_for, list(fields.items()), FakeEnv.TWILIO_AUTH_TOKEN)
    headers = {"x-twilio-signature": signature}
    return client.post(path, data=fields, headers=headers).status_code


@pytest.mark.parametrize("folder", ["", FOLDER])
def test_the_same_app_answers_at_both_addresses(client: TestClient, folder: str) -> None:
    assert client.get(f"{folder}/health").json()["status"] == "ok"
    # The locks are on at both.
    assert client.post(f"{folder}/agent/hold", json={}).status_code == 401
    assert client.post(f"{folder}/after-call", content=b"{}").status_code == 401
    assert client.post(f"{folder}/twilio/voice").status_code == 403
    # So is the size limit.
    too_big = b"x" * (LONGEST_BODY + 1)
    assert client.post(f"{folder}/api/session", content=too_big).status_code == 413


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_the_pages_old_address_sends_visitors_to_the_new_one(
    client: TestClient, method: str
) -> None:
    answer = client.request(method, "/")
    assert answer.status_code == 302
    assert answer.headers["location"] == "https://brunostuger.com/voice"


def test_twilio_still_reaches_the_phone_line_at_the_back_door(client: TestClient) -> None:
    url = "https://demo.brunostuger.com/twilio/voice"
    assert signed_call(client, "/twilio/voice", url) == 200
    # A signature only counts for the address Twilio was given.
    assert signed_call(client, f"{FOLDER}/twilio/voice", url) == 403
    assert signed_call(client, "/twilio/voice", f"{address.PAGE}/twilio/voice") == 403


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
@pytest.mark.parametrize("folder", ["", FOLDER])
def test_fastapis_own_pages_are_off_at_both(client: TestClient, folder: str, path: str) -> None:
    assert client.get(folder + path).status_code == 404
