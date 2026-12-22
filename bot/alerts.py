# -*- coding: utf-8 -*-
"""
41 Alert System
===============
Monitors active matches every second.  During the :33–:41 window, the moment
a draft finishes (match enters WAITING_REPORT) an alert is sent to the queue
channel warning players not to re-queue yet.  At :42 a "Safe to Queue"
message is sent — but only if an alert was triggered this hour.

A match already being played when the window opens gets no alert.  Until Dec
2026 it did: the check asked only whether a match was waiting for its result,
so at :33 every running match "just completed" a draft that ended long ago.
"""

from datetime import datetime
from nextcord import Embed, Colour
import bot
from core.client import dc
from core.console import log


# ── Per-channel state ─────────────────────────────────────────────────────
# { qc_id: {'alert_hour': int, 'safe_sent': bool} }
_channel_state: dict = {}

# IDs of the matches that were already past their draft at the last look, so a
# draft counts as finished only on the tick it finishes.  None until the first
# look after a start: matches restored by a redeploy were already being played.
_past_draft: set | None = None


# ── Embed builders ────────────────────────────────────────────────────────

def _alert_embed(queue_name: str) -> Embed:
    return Embed(
        colour=Colour(0xe67e22),
        title="⚠️ 41 Alert — Draft Locked In!",
        description=(
            f"A **{queue_name}** draft has just completed near the top of the hour.\n\n"
            "**Do not add to the queue yet.** "
            "Wait for the ✅ **Safe to Queue** message at :42 before re-queuing."
        )
    )


def _safe_embed() -> Embed:
    return Embed(
        colour=Colour(0x27b75e),
        title="✅ Safe to Queue!",
        description="The active match is underway. It is now safe to add to the queue again."
    )


# ── Send helpers ──────────────────────────────────────────────────────────

async def _send_alert(m) -> None:
    channel = dc.get_channel(m.qc.id)
    if channel is None:
        return
    try:
        await channel.send(embed=_alert_embed(m.queue.name))
        log.info(f"[41 Alert] Fired for match {m.id} in #{channel.name}")
    except Exception as exc:
        log.error(f"[41 Alert] Send failed: {exc}")


async def _send_safe(qc_id: int) -> None:
    channel = dc.get_channel(qc_id)
    if channel is None:
        return
    try:
        await channel.send(embed=_safe_embed())
        log.info(f"[Safe to Queue] Sent to #{channel.name}")
    except Exception as exc:
        log.error(f"[Safe to Queue] Send failed: {exc}")


# ── Background think hook (called every ~1 s) ─────────────────────────────

async def think(frame_time: float) -> None:
    """
    Registered in dc.events['on_think'] by bot/events.py.

    Always   Note which matches have finished their draft since the last look.
    :33–:41  Fire the 41 Alert for each of those immediately.
    :42      For every channel that received an alert this hour, send the
             Safe to Queue message (once per hour per channel).
    """
    global _past_draft
    if not bot.bot_ready:
        return

    playing = {m.id: m for m in bot.active_matches if m.state == m.WAITING_REPORT}
    just_drafted = [m for mid, m in playing.items() if _past_draft is not None and mid not in _past_draft]
    _past_draft = set(playing)

    now    = datetime.fromtimestamp(frame_time)
    minute = now.minute
    hour   = now.hour

    # ── :33–:41 : drafts that finished inside the alert window ────────────
    if 33 <= minute <= 41:
        for m in just_drafted:
            state = _channel_state.setdefault(
                m.qc.id, {'alert_hour': -1, 'safe_sent': False}
            )
            state['alert_hour'] = hour
            state['safe_sent']  = False
            await _send_alert(m)

    # ── :42 : Safe to Queue for any channel whose alert fired this hour ───
    elif minute == 42:
        for qc_id, state in list(_channel_state.items()):
            if state['alert_hour'] == hour and not state['safe_sent']:
                state['safe_sent'] = True
                await _send_safe(qc_id)
