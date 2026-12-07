"""The web routes of the demo backend (FastAPI).

Cloudflare hands every request to `app` (see src/entry.py). Secrets, the database,
Google, the web client and the rate limit come in through `get_env`, `get_database`,
`get_google`, `get_http` and `get_session_limit`, so the tests can swap them for fakes.
"""

import hmac
import logging
import platform
import time
from typing import Annotated, Any, Protocol, cast

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from pydantic import ValidationError

from towdemo import visitors
from towdemo.database import D1Database, Database
from towdemo.google import GoogleMaps, HttpClient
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
    SessionAnswer,
    SessionRequest,
)
from towdemo.places import find_place
from towdemo.quotes import apply_discount, get_quote
from towdemo.signatures import InvalidSignatureError, verify_elevenlabs_signature
from towdemo.turnstile import RobotCheckDownError, passed_robot_check

logger = logging.getLogger(__name__)

app = FastAPI(title="Bruno's Towing demo backend")


class WorkerEnv(Protocol):
    """What Cloudflare hands the Worker on every request: its secrets and services."""

    ELEVENLABS_WEBHOOK_SECRET: str
    AGENT_TOOL_SECRET: str
    GOOGLE_MAPS_API_KEY: str
    TURNSTILE_SECRET_KEY: str
    VISITOR_HASH_SECRET: str
    DB: Any
    SESSION_LIMIT: Any


class RateLimit(Protocol):
    """A brake on floods: counts requests per visitor in short windows (see wrangler.jsonc)."""

    async def allow(self, key: str) -> bool: ...


def get_env(request: Request) -> WorkerEnv:
    return cast(WorkerEnv, request.scope["env"])


def get_database(env: Annotated[WorkerEnv, Depends(get_env)]) -> Database:
    return D1Database(env.DB)


def get_google(env: Annotated[WorkerEnv, Depends(get_env)]) -> GoogleMaps:
    # Imported here because Cloudflare's fetch only exists on Cloudflare, not in the tests.
    from towdemo.workers_fetch import WorkersHttpClient

    return GoogleMaps(WorkersHttpClient(), getattr(env, "GOOGLE_MAPS_API_KEY", ""))


def get_http() -> HttpClient:
    from towdemo.workers_fetch import WorkersHttpClient

    return WorkersHttpClient()


def get_session_limit(env: Annotated[WorkerEnv, Depends(get_env)]) -> RateLimit:
    binding = getattr(env, "SESSION_LIMIT", None)
    if binding is None:
        logger.error("The SESSION_LIMIT rate limit is missing, so visits are locked")
        raise HTTPException(status_code=503, detail="Visits are not set up")
    # Imported here because it needs Cloudflare's JavaScript, which the tests don't have.
    from towdemo.workers_ratelimit import WorkersRateLimit

    return WorkersRateLimit(binding)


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
Http = Annotated[HttpClient, Depends(get_http)]
SessionLimit = Annotated[RateLimit, Depends(get_session_limit)]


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


@app.post("/api/session")
async def api_session(
    body: SessionRequest,
    request: Request,
    response: Response,
    env: Env,
    database: Db,
    http: Http,
    limit: SessionLimit,
) -> SessionAnswer:
    """The demo page asks who the visitor is and how many calls are left today.

    A visitor with a working ticket (the cookie) keeps it. Anyone else must pass the
    robot check first, then gets a new ticket. Errors: 403 when the robot check fails,
    429 after too many requests from one internet address, 503 when something it needs
    (the secrets, the rate limit, the robot check, the database) isn't set up or answering.
    """
    response.headers["cache-control"] = "no-store"
    secret = getattr(env, "VISITOR_HASH_SECRET", "")
    robot_secret = getattr(env, "TURNSTILE_SECRET_KEY", "")
    if len(secret) < visitors.MIN_SECRET or not robot_secret:
        logger.error("VISITOR_HASH_SECRET or TURNSTILE_SECRET_KEY is not set, so visits are locked")
        raise HTTPException(status_code=503, detail="Visits are not set up")

    # Cloudflare sets this header to the visitor's real internet address; nobody can fake it.
    ip = request.headers.get("cf-connecting-ip", "")
    try:
        address = visitors.scramble_address(ip, secret)
    except ValueError as error:
        raise HTTPException(status_code=400, detail="No visitor address") from error

    try:
        allowed = await limit.allow(f"session:{address}")
    except Exception as error:
        logger.exception("The rate limit check failed")
        raise HTTPException(status_code=503, detail="Try again in a moment") from error
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Try again in a minute.",
            headers={"retry-after": "60"},
        )

    async def robot_check() -> bool:
        return await passed_robot_check(http, robot_secret, body.turnstile_token, ip)

    try:
        visit = await visitors.open_visit(
            database, request.cookies.get(visitors.COOKIE, ""), address, robot_check
        )
    except visitors.RobotCheckFailedError as error:
        raise HTTPException(status_code=403, detail="The robot check didn't pass") from error
    except RobotCheckDownError as error:
        raise HTTPException(status_code=503, detail="The robot check isn't answering") from error
    except Exception as error:
        logger.exception("Opening a visit failed")
        raise HTTPException(status_code=503, detail="Try again in a moment") from error

    if visit.new_ticket:
        response.set_cookie(
            visitors.COOKIE,
            visit.new_ticket,
            max_age=visitors.VISITOR_DAYS * 24 * 60 * 60,
            path="/",
            secure=True,
            httponly=True,
            samesite="strict",
        )
    return SessionAnswer(your_calls_left=visit.left.yours, demo_calls_left=visit.left.demo)
