"""caller_asked_to_wait: the first half of a hold.

When the caller asks for a moment ("hold on, let me find the address"), the agent says
its short hold line inside this tool call ("Sure, take your time."). This answer then
tells it to start the quiet wait with skip_turn, ElevenLabs' built-in "say nothing"
tool, so it doesn't keep talking while the caller is busy. It answers at once and
needs no database: there's nothing to look up or save.
"""

import logging

from towdemo.models import HoldAnswer, HoldRequest

logger = logging.getLogger(__name__)

HOLD = (
    "Your hold line is said. Now use skip_turn right away, with no words, and stay quiet "
    "until the caller is clearly back. Background noise or someone else talking is not "
    "them being back: use skip_turn again. If they ask for more time again, use "
    "caller_asked_to_wait again."
)


async def caller_asked_to_wait(request: HoldRequest) -> HoldAnswer:
    logger.info("caller_asked_to_wait call_id=%s", bool(request.conversation_id))
    return HoldAnswer(ok=True, message_for_agent=HOLD)
