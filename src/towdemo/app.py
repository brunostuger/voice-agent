"""The web routes of the demo backend (FastAPI).

Cloudflare hands every request to `app` (see src/entry.py). Secrets, the
database and Google come in through `get_env`, `get_database` and `get_google`,
so the tests can swap them for fakes.
"""

import hmac
import logging
import platform
import time
from typing import Annotated, Any, Protocol, cast

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import ValidationError

from towdemo.database import D1Database, Database
from towdemo.google import GoogleMaps
from towdemo.hold import caller_asked_to_wait
from towdemo.jobs import save_call_details
from towdemo.models import (
    AfterCallEvent,
    ApplyDiscountAnswer,
    ApplyDiscountRequest,
    FindPlaceAnswer,
    FindPlaceRequest,
    GetQuoteAnswer,
    GetQuoteRequest,
    Health,
    Hello,
    HoldAnswer,
    HoldRequest,
    Received,
    SaveDetailsAnswer,
    SaveDetailsRequest,
)
from towdemo.places import find_place
from towdemo.quotes import apply_discount, get_quote
from towdemo.signatures import InvalidSignatureError, verify_elevenlabs_signature

logger = logging.getLogger(__name__)

app = FastAPI(title="Bruno's Towing demo backend")


class WorkerEnv(Protocol):
    """What Cloudflare hands the Worker on every request: its secrets and services."""

    ELEVENLABS_WEBHOOK_SECRET: str
    AGENT_TOOL_SECRET: str
    GOOGLE_MAPS_API_KEY: str
    DB: Any


def get_env(request: Request) -> WorkerEnv:
    return cast(WorkerEnv, request.scope["env"])


def get_database(env: Annotated[WorkerEnv, Depends(get_env)]) -> Database:
    return D1Database(env.DB)


def get_google(env: Annotated[WorkerEnv, Depends(get_env)]) -> GoogleMaps:
    # Imported here because Cloudflare's fetch only exists on Cloudflare, not in the tests.
    from towdemo.workers_fetch import WorkersHttpClient

    return GoogleMaps(WorkersHttpClient(), getattr(env, "GOOGLE_MAPS_API_KEY", ""))


def check_tool_secret(
    env: Annotated[WorkerEnv, Depends(get_env)],
    x_tool_secret: Annotated[str, Header()] = "",
) -> None:
    """Only the voice agent may use its tools: every request must carry the shared secret.

    With no secret set on the server, every request is turned away (locked by default).
    """
    secret = getattr(env, "AGENT_TOOL_SECRET", "")
    if not secret:
        logger.error("AGENT_TOOL_SECRET is not set, so the agent's tools are locked")
        raise HTTPException(status_code=503, detail="Tools are not set up")
    if not hmac.compare_digest(x_tool_secret.encode(), secret.encode()):
        raise HTTPException(status_code=401, detail="Missing or wrong tool secret")


Env = Annotated[WorkerEnv, Depends(get_env)]
Db = Annotated[Database, Depends(get_database)]
Google = Annotated[GoogleMaps, Depends(get_google)]


@app.get("/")
async def hello() -> Hello:
    return Hello(service="Bruno's Towing demo backend", python=platform.python_version())


@app.get("/health")
async def health(database: Db) -> Health:
    try:
        reachable = await database.is_reachable()
    except Exception:
        logger.exception("Database check failed")
        reachable = False
    if not reachable:
        raise HTTPException(status_code=503, detail="Database unreachable")
    return Health(status="ok", python=platform.python_version(), database="ok")


@app.post("/after-call")
async def after_call(request: Request, env: Env) -> Received:
    """ElevenLabs sends a report here after every demo call.

    For now it checks the signature and logs which call it was. Scoring the
    call and posting to Slack come later.
    """
    secret = getattr(env, "ELEVENLABS_WEBHOOK_SECRET", "")
    if not secret:
        logger.error("ELEVENLABS_WEBHOOK_SECRET is not set")
        raise HTTPException(status_code=500, detail="Server not configured")

    raw_body = await request.body()
    try:
        verify_elevenlabs_signature(
            raw_body, request.headers.get("elevenlabs-signature"), secret, now=time.time()
        )
    except InvalidSignatureError as error:
        logger.warning("Rejected an after-call report: %s", error)
        raise HTTPException(status_code=401, detail="Invalid signature") from error

    try:
        event = AfterCallEvent.model_validate_json(raw_body)
    except ValidationError as error:
        logger.warning("After-call report had an unexpected shape")
        raise HTTPException(status_code=400, detail="Unexpected report format") from error

    logger.info(
        "After-call report: type=%s conversation=%s agent=%s",
        event.type,
        event.data.conversation_id,
        event.data.agent_id,
    )
    return Received()


@app.post(
    "/agent/find-place",
    dependencies=[Depends(check_tool_secret)],
    response_model_exclude_none=True,
)
async def agent_find_place(
    request: FindPlaceRequest, google: Google, database: Db
) -> FindPlaceAnswer:
    """The agent's find_place tool: turns what the caller said into a checked place."""
    return await find_place(request, google, database)


@app.post(
    "/agent/quote",
    dependencies=[Depends(check_tool_secret)],
    response_model_exclude_none=True,
)
async def agent_get_quote(request: GetQuoteRequest, google: Google, database: Db) -> GetQuoteAnswer:
    """The agent's get_quote tool: the price, or the next question to ask first."""
    return await get_quote(request, google, database)


@app.post(
    "/agent/discount",
    dependencies=[Depends(check_tool_secret)],
    response_model_exclude_none=True,
)
async def agent_apply_discount(request: ApplyDiscountRequest, database: Db) -> ApplyDiscountAnswer:
    """The agent's apply_discount tool: the one-time discount on this call's last price."""
    return await apply_discount(request, database)


@app.post(
    "/agent/save-details",
    dependencies=[Depends(check_tool_secret)],
    response_model_exclude_none=True,
)
async def agent_save_details(request: SaveDetailsRequest, database: Db) -> SaveDetailsAnswer:
    """The agent's save_call_details tool: saves the job once, and gives the agent its close."""
    return await save_call_details(request, database)


@app.post(
    "/agent/hold",
    dependencies=[Depends(check_tool_secret)],
    response_model_exclude_none=True,
)
async def agent_hold(request: HoldRequest) -> HoldAnswer:
    """The agent's caller_asked_to_wait tool: tells it to wait quietly while the caller is busy."""
    return await caller_asked_to_wait(request)
