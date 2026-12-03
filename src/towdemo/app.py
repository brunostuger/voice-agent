"""The web routes of the demo backend (FastAPI).

Cloudflare hands every request to `app` (see src/entry.py). Secrets and the
database come in through `get_env` and `get_database`, so the tests can swap
them for fakes.
"""

import logging
import platform
import time
from typing import Annotated, Any, Protocol, cast

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import ValidationError

from towdemo.database import D1Database, Database
from towdemo.models import AfterCallEvent, Health, Hello, Received
from towdemo.signatures import InvalidSignatureError, verify_elevenlabs_signature

logger = logging.getLogger(__name__)

app = FastAPI(title="Bruno's Towing demo backend")


class WorkerEnv(Protocol):
    """What Cloudflare hands the Worker on every request: its secrets and services."""

    ELEVENLABS_WEBHOOK_SECRET: str
    DB: Any


def get_env(request: Request) -> WorkerEnv:
    return cast(WorkerEnv, request.scope["env"])


def get_database(env: Annotated[WorkerEnv, Depends(get_env)]) -> Database:
    return D1Database(env.DB)


Env = Annotated[WorkerEnv, Depends(get_env)]
Db = Annotated[Database, Depends(get_database)]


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
