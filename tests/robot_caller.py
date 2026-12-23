"""The robot caller: phones the real dispatcher with a computer voice and measures the call.

It plays the callers in robot_callers.py. For each one it:

1. asks ElevenLabs for a one-time link to the demo agent and opens the call,
2. writes the call in the demo's database, so the server scores it like a visitor's call,
3. talks: an AI decides the caller's next sentence and the Mac's own voice says it, sent as
   sound in real time, so the agent has to listen the way it does on the phone,
4. reads the finished call back and saves the numbers in robot_results.json.

It needs a Mac (for the voices), the keys in .env and Wrangler signed in to Cloudflare (with
CLOUDFLARE_ACCOUNT_ID set too, if that login has more than one account). A call
costs about 35 cents. ElevenLabs lets the demo agent take 2 calls at once, so 2 run together:

    uv run --env-file .env tests/robot_caller.py                      (all ten, about 10 minutes)
    uv run --env-file .env tests/robot_caller.py "motorhome"          (only the ones you name)

The calls count toward the demo's own limits (20 calls a day, 300 minutes a month), so all ten
use half of what visitors get that day.

The words of the calls are printed but not saved: they hold Google's addresses, which may not
be kept here. The results hold only our own measurements.
"""

import asyncio
import base64
import contextlib
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx2
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from robot_callers import CALLERS, Caller
from towdemo.budget import los_angeles_day
from towdemo.call_record import REPLY_WAIT
from towdemo.calls import (
    CONVERSATION_ID,
    START_PROCEDURES,
    call_start_values,
    values_fingerprint,
)
from towdemo.judge import MODEL, RESPONSES_URL, answer_text

WRANGLER = ["npx", "wrangler", "d1", "execute", "brunostuger-demo-db", "--remote", "--json"]
RESULTS = Path(__file__).with_name("robot_results.json")
ELEVENLABS = "https://api.elevenlabs.io/v1/convai/"
AT_ONCE = 2
"""The demo agent takes 2 calls at the same time."""
BYTES_A_SECOND = 8000
"""Phone sound (mu-law, 8000 Hz) is one byte for each of its 8000 samples a second."""
CHUNK_SECONDS = 0.1
SILENCE = b"\xff"
"""One sample of silence in phone sound."""
PAUSE_SECONDS = 0.6
"""How long the caller waits after the agent stops talking, like a person does."""
SOUND_SECONDS = 1.0
"""How long the agent's sound may take to arrive after its words."""
QUIET_SECONDS = 20.0
"""After this long with nobody talking, the caller asks if anyone is there. The longest hold on
purpose, for the discount, takes 15."""
LONGEST_CALL = 330.0
"""The agent hangs up after 300 seconds. This is only for a line that got stuck."""
VISITOR = "robot-caller"
"""Who these calls belong to in the database. A real visitor's id is a 64-letter fingerprint,
so nobody's page can ever show them."""

ROLE = """\
You are a caller on the phone with a towing company's dispatcher. This is your story:

{story}

Say your next line. Rules:
- Talk like a real person on the phone: one short sentence, everyday words, no lists.
- Answer only what was just asked. Keep the rest of your story for when they ask.
- When they read a place back and its name is right, just say yes. You don't know street numbers.
- Say only facts from your story. If they ask something it doesn't cover, say you don't know.
- Say phone numbers in digits, like 310-555-0100.
- Always answer a question, also "anything else?".
- Only when the dispatcher's last line asks nothing and only says that they're looking \
something up, saving it or asking you to hold, or when they said goodbye, stay quiet: answer \
with ""."""

NEXT_LINE = {
    "type": "object",
    "properties": {"say": {"type": "string"}},
    "required": ["say"],
    "additionalProperties": False,
}


def speech(voice: str, text: str) -> bytes:
    """The sentence as phone sound, spoken by the Mac."""
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "line.wav"
        # The text comes after "--", so a sentence can never be read as an option.
        command = ["say", "-v", voice, "-o", str(file), "--data-format=ulaw@8000", "--", text]
        subprocess.run(command, check=True, timeout=20)
        wav = file.read_bytes()
    return wav[wav.index(b"data") + 8 :]


class RobotCall:
    """One phone call with the agent."""

    def __init__(self, caller: Caller, http: httpx2.AsyncClient) -> None:
        self.caller = caller
        self.http = http
        self.conversation_id = ""
        self.lines: list[str] = []
        """What was said, like "Dispatcher: Where's the car right now?"."""
        self.to_say = bytearray()
        """Sound the caller hasn't sent yet."""
        self.agent_talks_until = 0.0
        """When the agent's sound will have finished playing at the caller's end."""
        self.agent_spoke = asyncio.Event()
        """Set when there's a new line from the agent to answer."""

    async def run(self) -> None:
        link = await self.http.get(
            ELEVENLABS + "conversation/get-signed-url",
            params={"agent_id": os.environ["ELEVENLABS_AGENT_ID"]},
            headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]},
        )
        link.raise_for_status()
        values = call_start_values()
        async with websockets.connect(link.json()["signed_url"], max_size=None) as line:
            await line.send(
                json.dumps(
                    {
                        "type": "conversation_initiation_client_data",
                        "dynamic_variables": values,
                        "start_procedure_ids": START_PROCEDURES,
                    }
                )
            )
            # A task group, so a mistake in any part stops the call instead of hanging it.
            async with asyncio.TaskGroup() as parts:
                talking = parts.create_task(self._talk())
                sending = parts.create_task(self._send_sound(line))
                with contextlib.suppress(websockets.ConnectionClosed, TimeoutError):
                    async with asyncio.timeout(LONGEST_CALL):
                        async for message in line:
                            await self._hear(line, json.loads(message), values, parts)
                talking.cancel()
                sending.cancel()
        if not self.conversation_id:
            raise RuntimeError("The line dropped before the call began")

    async def _hear(
        self,
        line: websockets.ClientConnection,
        message: dict[str, Any],
        values: dict[str, str],
        parts: asyncio.TaskGroup,
    ) -> None:
        now = time.monotonic()
        match message.get("type"):
            case "ping":
                event = message["ping_event"]["event_id"]
                await line.send(json.dumps({"type": "pong", "event_id": event}))
            case "conversation_initiation_metadata":
                start = message["conversation_initiation_metadata_event"]
                formats = {start["agent_output_audio_format"], start["user_input_audio_format"]}
                if formats != {"ulaw_8000"}:
                    raise RuntimeError(f"The agent speaks {formats}, not phone sound")
                self.conversation_id = start["conversation_id"]
                # On the side, because it takes a few seconds and the agent is already talking.
                parts.create_task(asyncio.to_thread(write_down, self.conversation_id, values))
            case "audio":
                sound = base64.b64decode(message["audio_event"]["audio_base_64"])
                starts = max(self.agent_talks_until, now)
                self.agent_talks_until = starts + len(sound) / BYTES_A_SECOND
            case "interruption":
                self.agent_talks_until = now
            case "agent_response":
                said = message["agent_response_event"]["agent_response"].strip()
                if said:
                    self._write("Dispatcher", said)
                    # The words can come before their sound, so leave it time to arrive.
                    self.agent_talks_until = max(self.agent_talks_until, now + SOUND_SECONDS)
                    self.agent_spoke.set()
            case "user_transcript":
                heard = message["user_transcription_event"]["user_transcript"]
                print(f"  [{self.caller.name}] (the agent heard: {heard})")

    async def _talk(self) -> None:
        """The caller's side: wait for the agent to finish, then say the next line."""
        await self.agent_spoke.wait()
        while True:
            self.agent_spoke.clear()
            first = not any(line.startswith("Caller:") for line in self.lines)
            text = self.caller.opens_with if first else await self._next_line()
            while time.monotonic() < self.agent_talks_until + PAUSE_SECONDS:
                await asyncio.sleep(0.05)
            if self.agent_spoke.is_set():
                continue  # the agent said more in the meantime, so think again
            if text:
                await self._say(text)
            try:
                async with asyncio.timeout(QUIET_SECONDS):
                    await self.agent_spoke.wait()
            except TimeoutError:
                await self._say("Hello? Are you still there?")
                await self.agent_spoke.wait()

    async def _say(self, text: str) -> None:
        self._write("Caller", text)
        self.to_say += await asyncio.to_thread(speech, self.caller.voice, text)
        while self.to_say:
            await asyncio.sleep(0.05)

    async def _next_line(self) -> str:
        """What the caller says next, or "" to stay quiet."""
        answer = await self.http.post(
            RESPONSES_URL,
            headers={"authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            json={
                "model": MODEL,
                "store": False,
                "reasoning": {"effort": "low"},
                "instructions": ROLE.format(story=self.caller.story),
                "input": "\n".join(self.lines),
                "text": {
                    "format": {
                        "type": "json_schema",
                        "name": "next_line",
                        "strict": True,
                        "schema": NEXT_LINE,
                    }
                },
            },
        )
        answer.raise_for_status()
        return str(json.loads(answer_text(answer.json()))["say"]).strip()

    async def _send_sound(self, line: websockets.ClientConnection) -> None:
        """Sends sound the whole call, as fast as time passes: the caller's words, or silence
        when they aren't talking, like an open microphone."""
        size = int(BYTES_A_SECOND * CHUNK_SECONDS)
        next_chunk = time.monotonic()
        while True:
            chunk = bytes(self.to_say[:size]).ljust(size, SILENCE)
            del self.to_say[:size]
            try:
                await line.send(json.dumps({"user_audio_chunk": base64.b64encode(chunk).decode()}))
            except websockets.ConnectionClosed:
                return  # the agent hung up
            next_chunk += CHUNK_SECONDS
            await asyncio.sleep(max(0.0, next_chunk - time.monotonic()))

    def _write(self, who: str, text: str) -> None:
        self.lines.append(f"{who}: {text}")
        print(f"  [{self.caller.name}] {who}: {text}")


def write_down(conversation_id: str, values: dict[str, str]) -> None:
    """Writes the call in the live database the way the server does for a browser call. Without
    this the server couldn't tell which opening values the call was given."""
    if not CONVERSATION_ID.fullmatch(conversation_id):
        raise RuntimeError("Not a call id")
    day = los_angeles_day()
    database(
        "INSERT INTO demo_calls (conversation_id, visitor_id, address_key, way, day, month,"
        f" values_key) VALUES ('{conversation_id}', '{VISITOR}', '{VISITOR}', 'browser', '{day}',"
        f" '{day[:7]}', '{values_fingerprint(values)}')"
    )


def database(command: str) -> list[dict[str, Any]]:
    """Runs one command on the live database with Wrangler, and gives back the rows."""
    run = subprocess.run(
        [*WRANGLER, "--command", command],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if run.returncode:
        raise RuntimeError(f"The database refused: {run.stdout[-300:]} {run.stderr[-300:]}")
    rows: list[dict[str, Any]] = json.loads(run.stdout[run.stdout.index("[") :])[0]["results"]
    return rows


async def finished(http: httpx2.AsyncClient, conversation_id: str) -> dict[str, Any]:
    """ElevenLabs' record of the call, once it's written up (a few seconds after the call)."""
    for _ in range(40):
        answer = await http.get(
            f"{ELEVENLABS}conversations/{conversation_id}",
            headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"]},
        )
        answer.raise_for_status()
        record: dict[str, Any] = answer.json()
        if record["status"] in {"done", "failed"}:
            return record
        await asyncio.sleep(3)
    raise RuntimeError(f"{conversation_id} was never written up")


async def the_score(conversation_id: str) -> dict[str, Any]:
    """The server's own review of the call, once it's done."""
    for _ in range(20):
        rows = await asyncio.to_thread(
            database,
            "SELECT outcome, score, reasons, cost_cents FROM call_reviews"
            f" WHERE conversation_id = '{conversation_id}' AND finished_at IS NOT NULL",
        )
        if rows:
            return rows[0]
        await asyncio.sleep(3)
    raise RuntimeError(f"{conversation_id} never got its score")


def measure(record: dict[str, Any]) -> dict[str, Any]:
    """The numbers in ElevenLabs' record of a call: when things happened and how long the
    caller waited for each reply."""
    priced = booked = None
    waits: list[float] = []
    models: dict[str, int] = {}
    tools: dict[str, list[float]] = {}
    # Anything can be missing when a call was cut off, so nothing here counts on it.
    for turn in record.get("transcript") or []:
        at = turn.get("time_in_call_secs") or 0
        timing = (turn.get("conversation_turn_metrics") or {}).get("metrics") or {}
        wait = (timing.get(REPLY_WAIT) or {}).get("elapsed_time")
        # The greeting answers nobody, and a reply that uses a tool is listed twice.
        if wait and at > 0 and turn.get("message"):
            waits.append(round(wait, 2))
        for model in (turn.get("llm_usage") or {}).get("model_usage") or {}:
            models[model] = models.get(model, 0) + 1
        for result in turn.get("tool_results") or []:
            if result.get("type") == "system":
                continue
            name, answer = result.get("tool_name") or "", result.get("result_value") or ""
            tools.setdefault(name, []).append(round(result.get("tool_latency_secs") or 0, 1))
            if name.endswith("get_quote") and '"ok":true' in answer and "$" in answer:
                priced = priced or at
            if name.endswith("save_call_details") and "It's booked" in answer:
                booked = booked or at
    return {
        "seconds": (record.get("metadata") or {}).get("call_duration_secs"),
        "seconds_to_price": priced,
        "seconds_to_book": booked,
        "typical_wait": round(statistics.median(waits), 2) if waits else None,
        "longest_wait": max(waits, default=None),
        "replies_by_model": models,
        "tool_seconds": tools,
    }


async def one_call(
    caller: Caller, http: httpx2.AsyncClient, free: asyncio.Semaphore
) -> dict[str, Any]:
    async with free:
        call = RobotCall(caller, http)
        await call.run()
        print(f"  [{caller.name}] was {call.conversation_id}")
        record = await finished(http, call.conversation_id)
    review = await the_score(call.conversation_id)
    return {
        "caller": caller.name,
        "should_end": caller.should_end,
        "ended": review["outcome"],
        "score": review["score"],
        # Without the quotes: the agent's own lines can hold one of Google's addresses.
        "reasons": [
            {"points": reason["points"], "text": reason["text"]}
            for reason in json.loads(review["reasons"] or "[]")
        ],
        "cost_cents": review["cost_cents"],
        **measure(record),
    }


def save(callers: list[Caller], results: list[dict[str, Any] | BaseException]) -> None:
    """Saves each call that worked. A call that failed, or a caller who wasn't called this
    time, keeps the numbers it had."""
    saved = {}
    if RESULTS.exists():
        saved = {result["caller"]: result for result in json.loads(RESULTS.read_text())}
    for caller, result in zip(callers, results, strict=True):
        if isinstance(result, BaseException):
            print(f"  [{caller.name}] failed: {result!r}")
        else:
            saved[caller.name] = result
    in_order = [saved[caller.name] for caller in CALLERS if caller.name in saved]
    RESULTS.write_text(json.dumps(in_order, indent=2, ensure_ascii=False) + "\n")


def missing_voices(callers: list[Caller]) -> list[str]:
    """The voices this Mac doesn't have. It would use another one without saying so, and a
    Spanish caller in an English voice proves nothing."""
    run = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, check=True)
    # A line is like "Paulina             es_MX    # ¡Hola! Me llamo Paulina.", and some Macs
    # write that name as "Paulina (Spanish (Mexico))". The Mac knows the voice by both.
    installed = {re.split(r"\s+[a-z]{2,3}_", line)[0] for line in run.stdout.splitlines()}
    installed |= {name.split(" (")[0] for name in installed}
    return [caller.voice for caller in callers if caller.voice not in installed]


async def main(names: list[str]) -> None:
    callers = [caller for caller in CALLERS if not names or caller.name in names]
    if len(callers) != len(names or CALLERS):
        sys.exit(f"The callers are: {', '.join(caller.name for caller in CALLERS)}")
    # Trouble with the voices or the database should show before a paid call.
    if missing := missing_voices(callers):
        sys.exit(f"Add these voices in the Mac's settings first: {', '.join(missing)}")
    database("SELECT 1")
    free = asyncio.Semaphore(AT_ONCE)
    async with httpx2.AsyncClient(timeout=30) as http:
        calls = (one_call(caller, http, free) for caller in callers)
        save(callers, await asyncio.gather(*calls, return_exceptions=True))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
