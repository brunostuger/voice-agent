"""The web routes of the demo backend (FastAPI).

The demo page itself (web/) is plain files that Cloudflare serves before the Python code
runs; every other request goes to `app` (see src/entry.py). Phone calls to the demo number
come in from Twilio at /twilio/voice and /twilio/code (see phone.py). Secrets, the database,
Google, the web clients, the rate limits and the work that runs after an answer come in
through `get_env`, `get_database`, `get_google`, `get_http`, `get_elevenlabs`,
`get_review_http`, `get_session_limit`, `get_board_limit` and `get_after_answering`, so the
tests can swap them for fakes.
"""

import hmac
import logging
import platform
import time
from collections.abc import Callable, Coroutine
from typing import Annotated, Any, Protocol, cast
from urllib.parse import parse_qsl

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from pydantic import ValidationError

from towdemo import board, phone, visitors
from towdemo.after_call import ReviewHttp, review_call, setup_from
from towdemo.budget import CallBudget
from towdemo.calls import (
    START_PROCEDURES,
    CallTokenError,
    ElevenLabsHttp,
    call_start_values,
    get_call_token,
    values_fingerprint,
)
from towdemo.database import D1Database, Database
from towdemo.google import (
    BudgetSpentError,
    GoogleMaps,
    GoogleRefusedError,
    HttpClient,
    HttpError,
)
from towdemo.hold import caller_asked_to_wait
from towdemo.jobs import save_call_details
from towdemo.maps import picture_request
from towdemo.models import (
    AfterCallEvent,
    ApplyDiscountAnswer,
    ApplyDiscountRequest,
    BoardAnswer,
    CodeAnswer,
    CodeRequest,
    FindPlaceAnswer,
    FindPlaceRequest,
    GetQuoteAnswer,
    GetQuoteRequest,
    Health,
    HoldAnswer,
    HoldRequest,
    Received,
    SaveDetailsAnswer,
    SaveDetailsRequest,
    SessionAnswer,
    SessionRequest,
    TokenAnswer,
    TokenRequest,
)
from towdemo.places import find_place
from towdemo.quotes import apply_discount, get_quote
from towdemo.signatures import InvalidSignatureError, verify_elevenlabs_signature
from towdemo.turnstile import CALL, VISIT, RobotCheckDownError, passed_robot_check

logger = logging.getLogger(__name__)

app = FastAPI(title="BSV Towing demo backend")

TOO_MANY_CODES = "Too many phone codes from your internet address. Try again in 10 minutes."
"""What /api/code says when one address holds too many working codes. The page shows these
exact words (web/logic.js has the same line)."""

CALL_REPORT = "post_call_transcription"
"""The kind of ElevenLabs report that says a call is written up and ready to read."""
LONGEST_REPORT = 5_000_000
"""The biggest after-call report the server reads, in bytes. A 2-minute call's is about
110,000."""


class WorkerEnv(Protocol):
    """What Cloudflare hands the Worker on every request: its secrets and services."""

    ELEVENLABS_WEBHOOK_SECRET: str
    AGENT_TOOL_SECRET: str
    GOOGLE_MAPS_API_KEY: str
    TURNSTILE_SECRET_KEY: str
    VISITOR_HASH_SECRET: str
    ELEVENLABS_API_KEY: str
    ELEVENLABS_AGENT_ID: str
    TWILIO_ACCOUNT_SID: str
    TWILIO_AUTH_TOKEN: str
    OPENAI_API_KEY: str
    SLACK_WEBHOOK_URL: str
    DB: Any
    SESSION_LIMIT: Any
    BOARD_LIMIT: Any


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


def get_elevenlabs() -> ElevenLabsHttp:
    from towdemo.workers_fetch import WorkersHttpClient

    return WorkersHttpClient()


def get_review_http() -> ReviewHttp:
    from towdemo.workers_fetch import WorkersHttpClient

    return WorkersHttpClient()


type AfterAnswering = Callable[[Coroutine[Any, Any, None]], None]
"""Starts work that goes on after the answer has gone out."""


def get_after_answering() -> AfterAnswering:
    from towdemo.workers_background import run_after_answering

    return run_after_answering


def _rate_limit(env: WorkerEnv, name: str) -> RateLimit:
    binding = getattr(env, name, None)
    if binding is None:
        logger.error("The %s rate limit is missing, so visits are locked", name)
        raise HTTPException(status_code=503, detail="Visits are not set up")
    # Imported here because it needs Cloudflare's JavaScript, which the tests don't have.
    from towdemo.workers_ratelimit import WorkersRateLimit

    return WorkersRateLimit(binding)


def get_session_limit(env: Annotated[WorkerEnv, Depends(get_env)]) -> RateLimit:
    """10 requests a minute per internet address, for opening a visit and starting a call."""
    return _rate_limit(env, "SESSION_LIMIT")


def get_board_limit(env: Annotated[WorkerEnv, Depends(get_env)]) -> RateLimit:
    """A looser limit for the live board, which the page asks for every 2 seconds, and for
    its maps (counted on their own)."""
    return _rate_limit(env, "BOARD_LIMIT")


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
ElevenLabs = Annotated[ElevenLabsHttp, Depends(get_elevenlabs)]
ReviewWeb = Annotated[ReviewHttp, Depends(get_review_http)]
Afterwards = Annotated[AfterAnswering, Depends(get_after_answering)]
SessionLimit = Annotated[RateLimit, Depends(get_session_limit)]
BoardLimit = Annotated[RateLimit, Depends(get_board_limit)]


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
async def after_call(
    request: Request, env: Env, database: Db, http: ReviewWeb, afterwards: Afterwards
) -> Received:
    """ElevenLabs sends a report here after every demo call.

    It checks the signature, answers right away, and then reviews the call: its real
    length, its score and the Slack message (see after_call.py). The answer can't wait for
    that: ElevenLabs switches a webhook off when it keeps failing, and the review takes
    several seconds. The same report arriving twice is reviewed once.
    """
    secret = getattr(env, "ELEVENLABS_WEBHOOK_SECRET", "")
    if not secret:
        logger.error("ELEVENLABS_WEBHOOK_SECRET is not set")
        raise HTTPException(status_code=500, detail="Server not configured")

    raw_body = await _small_body(request, LONGEST_REPORT)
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
    setup = setup_from(env)
    # Only the demo's own agent, and only the report that says the call is ready to read.
    if event.type == CALL_REPORT and event.data.agent_id == setup.agent_id:
        afterwards(review_call(database, http, setup, event.data.conversation_id))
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


async def _small_body(request: Request, longest: int) -> bytes:
    """The request's body, or 413 when it's over `longest` bytes: first by the size the request
    says, so a huge body is refused without being read, then by the size really read."""
    too_big = HTTPException(status_code=413, detail="Too big")
    try:
        said = int(request.headers.get("content-length") or 0)
    except ValueError:
        said = 0
    if said > longest:
        raise too_big
    body = await request.body()
    if len(body) > longest:
        raise too_big
    return body


def _visitor_address(request: Request, env: WorkerEnv) -> tuple[str, str]:
    """The visitor's real internet address, and its scrambled stand-in (the address key).

    503 when the scrambling secret isn't set, 400 when there's no real address.
    """
    secret = getattr(env, "VISITOR_HASH_SECRET", "")
    if len(secret) < visitors.MIN_SECRET:
        logger.error("VISITOR_HASH_SECRET is not set, so visits are locked")
        raise HTTPException(status_code=503, detail="Visits are not set up")
    # Cloudflare sets this header to the visitor's real internet address; nobody can fake it.
    ip = request.headers.get("cf-connecting-ip", "")
    try:
        return ip, visitors.scramble_address(ip, secret)
    except ValueError as error:
        raise HTTPException(status_code=400, detail="No visitor address") from error


async def _slow_down(limit: RateLimit, key: str) -> None:
    """429 after too many requests for `key` in a minute; 503 if the count can't be made."""
    try:
        allowed = await limit.allow(key)
    except Exception as error:
        logger.exception("The rate limit check failed")
        raise HTTPException(status_code=503, detail="Try again in a moment") from error
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Try again in a minute.",
            headers={"retry-after": "60"},
        )


async def _known_visitor(request: Request, database: Database) -> str:
    """The visitor's id from their ticket (the cookie). 401 when they have no working
    ticket: the page must open a visit first (/api/session)."""
    known = visitors.visitor_id(request.cookies.get(visitors.COOKIE, ""))
    try:
        found = known is not None and await database.visitor_known(known, visitors.VISITOR_DAYS)
    except Exception as error:
        logger.exception("Checking a visitor's ticket failed")
        raise HTTPException(status_code=503, detail="Try again in a moment") from error
    if known is None or not found:
        raise HTTPException(status_code=401, detail="Open the demo page again")
    return known


async def _robot_check(http: HttpClient, secret: str, token: str, ip: str, action: str) -> bool:
    """The robot check, with "isn't answering" turned into 503 (try again)."""
    try:
        return await passed_robot_check(http, secret, token, ip, action)
    except RobotCheckDownError as error:
        raise HTTPException(status_code=503, detail="The robot check isn't answering") from error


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
    robot check first (made for the "visit" action), then gets a new ticket. Errors: 403
    when the robot check fails, 429 after too many requests from one internet address,
    503 when something it needs (the secrets, the rate limit, the robot check, the
    database) isn't set up or answering.
    """
    response.headers["cache-control"] = "no-store"
    robot_secret = getattr(env, "TURNSTILE_SECRET_KEY", "")
    if not robot_secret:
        logger.error("TURNSTILE_SECRET_KEY is not set, so visits are locked")
        raise HTTPException(status_code=503, detail="Visits are not set up")
    ip, address = _visitor_address(request, env)
    await _slow_down(limit, f"session:{address}")

    async def robot_check() -> bool:
        return await _robot_check(http, robot_secret, body.turnstile_token, ip, VISIT)

    try:
        visit = await visitors.open_visit(
            database, request.cookies.get(visitors.COOKIE, ""), address, robot_check
        )
    except visitors.RobotCheckFailedError as error:
        raise HTTPException(status_code=403, detail="The robot check didn't pass") from error
    except HTTPException:
        raise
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


@app.post("/api/token")
async def api_token(
    body: TokenRequest,
    request: Request,
    response: Response,
    env: Env,
    database: Db,
    http: Http,
    elevenlabs: ElevenLabs,
    limit: SessionLimit,
) -> TokenAnswer:
    """The visitor pressed "Talk to the dispatcher": ElevenLabs' pass for one browser call.

    In order: the visitor must have a working ticket (401 otherwise) and pass a fresh robot
    check made for the "call" action (403); they must have a call left (409 "No calls left
    today"); ElevenLabs gives a pass and the call's id (503 when it can't); the call is
    written down under that id, inside the limits (409 if someone used the last call in
    the meantime). Only then does the page get the pass. 429 after too many requests from
    one internet address, 503 when the secrets or the database aren't there.
    """
    response.headers["cache-control"] = "no-store"
    robot_secret = getattr(env, "TURNSTILE_SECRET_KEY", "")
    api_key = getattr(env, "ELEVENLABS_API_KEY", "")
    agent_id = getattr(env, "ELEVENLABS_AGENT_ID", "")
    if not (robot_secret and api_key and agent_id):
        logger.error("A secret for browser calls is missing, so calls are locked")
        raise HTTPException(status_code=503, detail="Calls are not set up")
    ip, address = _visitor_address(request, env)
    await _slow_down(limit, f"call:{address}")
    visitor = await _known_visitor(request, database)
    if not await _robot_check(http, robot_secret, body.turnstile_token, ip, CALL):
        raise HTTPException(status_code=403, detail="The robot check didn't pass")

    no_calls = HTTPException(status_code=409, detail="No calls left today")
    try:
        before = await visitors.calls_left(database, visitor, address)
    except Exception as error:
        logger.exception("Counting a visitor's calls failed")
        raise HTTPException(status_code=503, detail="Try again in a moment") from error
    if before.yours == 0:
        raise no_calls

    try:
        call = await get_call_token(elevenlabs, api_key, agent_id)
    except CallTokenError as error:
        raise HTTPException(
            status_code=503, detail="The demo line isn't answering. Try again in a minute."
        ) from error

    values = call_start_values()
    try:
        started = await visitors.start_call(
            database,
            visitor,
            address,
            "browser",
            conversation_id=call.conversation_id,
            values_key=values_fingerprint(values),
        )
    except Exception as error:
        logger.exception("Writing down a call failed")
        raise HTTPException(status_code=503, detail="Try again in a moment") from error
    if not started:
        raise no_calls

    # The call is written down, so the pass goes out even if the count below fails.
    try:
        left = await visitors.calls_left(database, visitor, address)
    except Exception:
        logger.exception("Counting the calls left failed after a call started")
        left = visitors.CallsLeft(yours=max(0, before.yours - 1), demo=max(0, before.demo - 1))
    return TokenAnswer(
        conversation_token=call.token,
        conversation_id=call.conversation_id,
        dynamic_variables=values,
        start_procedure_ids=START_PROCEDURES,
        your_calls_left=left.yours,
        demo_calls_left=left.demo,
    )


@app.post("/api/code")
async def api_code(
    body: CodeRequest,
    request: Request,
    response: Response,
    env: Env,
    database: Db,
    http: Http,
    limit: SessionLimit,
) -> CodeAnswer:
    """The visitor's code for calling the demo number: the one that still works, or a new one.

    A code starts a call, so it needs what a browser call needs: a working ticket (401
    otherwise) and a fresh robot check made for the "call" action (403). Then 409 "No
    calls left today", 429 after too many requests from one internet address or when that
    address already holds as many working codes as it may, 503 when a secret is missing,
    the database isn't answering or no free code turned up.
    """
    response.headers["cache-control"] = "no-store"
    robot_secret = getattr(env, "TURNSTILE_SECRET_KEY", "")
    if not robot_secret:
        logger.error("TURNSTILE_SECRET_KEY is not set, so phone codes are locked")
        raise HTTPException(status_code=503, detail="Calls are not set up")
    ip, address = _visitor_address(request, env)
    await _slow_down(limit, f"code:{address}")
    visitor = await _known_visitor(request, database)
    if not await _robot_check(http, robot_secret, body.turnstile_token, ip, CALL):
        raise HTTPException(status_code=403, detail="The robot check didn't pass")
    try:
        code = await visitors.get_code(database, visitor, address)
    except visitors.TooManyCodesError as error:
        raise HTTPException(
            status_code=429,
            detail=TOO_MANY_CODES,
            headers={"retry-after": str(visitors.CODE_MINUTES * 60)},
        ) from error
    except Exception as error:
        logger.exception("Getting a phone code failed")
        raise HTTPException(status_code=503, detail="Try again in a moment") from error
    if code is None:
        raise HTTPException(status_code=409, detail="No calls left today")
    return CodeAnswer(
        code=code.code, seconds_left=code.seconds_left, phone_number=phone.DEMO_NUMBER_SHOWN
    )


@app.get("/api/board")
async def api_board(
    request: Request, response: Response, env: Env, database: Db, limit: BoardLimit
) -> BoardAnswer:
    """The live board: this visitor's calls from the last day, with the jobs saved in them,
    and the calls left. The page asks for it every 2 seconds.

    401 without a working ticket, 429 after too many requests from one internet address
    (a looser limit than the other routes), 503 when the database isn't answering.
    """
    response.headers["cache-control"] = "no-store"
    _, address = _visitor_address(request, env)
    await _slow_down(limit, f"board:{address}")
    visitor = await _known_visitor(request, database)
    try:
        rows = await database.visitor_calls(visitor, board.BOARD_HOURS, board.MOST_CALLS)
        left = await visitors.calls_left(database, visitor, address)
    except Exception as error:
        logger.exception("Reading the board failed")
        raise HTTPException(status_code=503, detail="Try again in a moment") from error
    return BoardAnswer(
        your_calls_left=left.yours, demo_calls_left=left.demo, calls=board.board(rows)
    )


@app.get("/api/map")
async def api_map(
    request: Request,
    env: Env,
    database: Db,
    google: Google,
    limit: BoardLimit,
    call: Annotated[str, Query(max_length=100)],
    job: Annotated[int, Query(ge=1, le=1000)],
) -> Response:
    """The map of one job on the visitor's own board, as a PNG picture drawn by Google.

    Only the visitor's browser keeps the picture, for a day (as long as Google allows), so
    looking at it again costs nothing. Each new drawing counts in the call's Google budget.
    401 without a working ticket, 404 when the job isn't on this visitor's board or has no
    map, 429 after too many requests from one internet address, 503 when the map can't be
    drawn (the budget is used up, or Google or the database isn't answering).
    """
    _, address = _visitor_address(request, env)
    await _slow_down(limit, f"map:{address}")
    visitor = await _known_visitor(request, database)
    no_store = {"cache-control": "no-store"}
    not_loading = HTTPException(status_code=503, detail="The map isn't loading", headers=no_store)
    try:
        rows = await database.visitor_calls(visitor, board.BOARD_HOURS, board.MOST_CALLS)
        drawn = board.find_map(rows, call, job)
        if drawn is None:
            raise HTTPException(status_code=404, detail="No map for this job", headers=no_store)
        picture = await google.for_call(CallBudget(database, call)).draw_map(picture_request(drawn))
    except HTTPException:
        raise
    except (BudgetSpentError, GoogleRefusedError, HttpError, TimeoutError) as error:
        logger.warning("Drawing a map failed: %s %s", type(error).__name__, error)
        raise not_loading from error
    except Exception as error:
        logger.exception("Drawing a map failed")
        raise not_loading from error
    return Response(
        content=picture.content,
        media_type="image/png",
        headers={"cache-control": "private, max-age=86400", "x-content-type-options": "nosniff"},
    )


# Phone calls, from Twilio


async def twilio_call(request: Request, env: Env) -> phone.PhoneCall:
    """The call Twilio is asking about, once its request checks out: the demo's Twilio
    secrets are set (503 otherwise), the body is small (413), the signature is Twilio's
    (403) and it's about the demo's own Twilio account (403)."""
    auth_token = getattr(env, "TWILIO_AUTH_TOKEN", "")
    account = getattr(env, "TWILIO_ACCOUNT_SID", "")
    if not (auth_token and account):
        logger.error("A Twilio secret is missing, so phone calls are locked")
        raise HTTPException(status_code=503, detail="Phone calls are not set up")
    body = await _small_body(request, phone.LONGEST_BODY)
    params = parse_qsl(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    query = request.scope.get("query_string", b"").decode("latin-1")
    url = phone.PUBLIC_ORIGIN + request.url.path + (f"?{query}" if query else "")
    signature = request.headers.get("x-twilio-signature", "")
    if not phone.signed_by_twilio(url, params, auth_token, signature):
        logger.warning("Turned away a phone request without Twilio's signature")
        raise HTTPException(status_code=403, detail="Not signed by Twilio")
    fields = dict(params)
    if fields.get("AccountSid") != account:
        logger.warning("Turned away a phone request for another Twilio account")
        raise HTTPException(status_code=403, detail="Not the demo's Twilio account")
    return phone.PhoneCall(
        call_sid=fields.get("CallSid", ""),
        caller=fields.get("From", ""),
        called=fields.get("To", ""),
        digits=fields.get("Digits", ""),
    )


TwilioCall = Annotated[phone.PhoneCall, Depends(twilio_call)]


def _twiml(text: str) -> Response:
    return Response(content=text, media_type="text/xml")


def _hash_secret(env: WorkerEnv) -> str:
    secret = getattr(env, "VISITOR_HASH_SECRET", "")
    if len(secret) < visitors.MIN_SECRET:
        logger.error("VISITOR_HASH_SECRET is not set, so phone calls are locked")
        raise HTTPException(status_code=503, detail="Phone calls are not set up")
    return str(secret)


@app.post("/twilio/voice")
async def twilio_voice(call: TwilioCall, env: Env, database: Db) -> Response:
    """Someone called the demo number: Twilio asks what to do. The answer is TwiML that asks
    for the code from the demo page, or says why this caller can't try it right now."""
    secret = _hash_secret(env)
    try:
        return _twiml(await phone.answer(database, call, secret))
    except Exception:
        logger.exception("Answering phone call %s failed", call.call_sid)
        return _twiml(phone.hang_up(phone.NOT_ANSWERING))


@app.post("/twilio/code")
async def twilio_code(
    request: Request, call: TwilioCall, env: Env, database: Db, elevenlabs: ElevenLabs
) -> Response:
    """The caller typed a code: TwiML that connects them to the agent, asks again (3 tries
    per call) or says goodbye."""
    setup = phone.PhoneSetup(
        _hash_secret(env),
        getattr(env, "ELEVENLABS_API_KEY", ""),
        getattr(env, "ELEVENLABS_AGENT_ID", ""),
    )
    if not (setup.api_key and setup.agent_id):
        logger.error("An ElevenLabs secret is missing, so phone calls are locked")
        raise HTTPException(status_code=503, detail="Phone calls are not set up")
    this_try = phone.try_number(request.query_params.get("try", ""))
    try:
        return _twiml(await phone.take_code(database, elevenlabs, setup, call, this_try))
    except Exception:
        logger.exception("Taking a code on phone call %s failed", call.call_sid)
        return _twiml(phone.hang_up(phone.CODE_NOT_ANSWERING))
