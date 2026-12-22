# -*- coding: utf-8 -*-
"""DM the owner when the bot logs an error (Dec 2026).

Errors only went to Railway's log, which nobody reads until something is
visibly broken. Now core.console's log.error() also hands each one to note(),
and the next tick DMs what's waiting to constants.ERROR_DM_USER_ID (None turns
this off).

One kind of error (the same text apart from the numbers in it) is DMed at most
once an hour, with a count of how often it happened since the last DM, and
there are never more than MAX_PER_HOUR DMs in all. When each kind was last sent
is part of the saved state, so a redeploy doesn't start the hour over.

The first start with this version sends one DM to say it's on: without it, closed
DMs would look just like a bot that never has a problem."""
from __future__ import annotations

import re
import traceback
from hashlib import md5
from time import time

import bot
from bot.constants import ERROR_DM_USER_ID
from core.client import dc
from core.console import log
from core.utils import spawn

QUIET_FOR = 60 * 60
MAX_PER_HOUR = 6

# Logged as errors, but no news: a press that reached the bot late, and the line
# after "CRITICAL: supervised task ... crashed".
_IGNORED = ("Skipping an outdated interaction.", "Stopping event loop")


def kind_of(text: str) -> str:
	"""A short fingerprint of an error: the same for every repeat of it,
	whatever the ids and times in it. The first line says what the bot was
	doing, the last one what went wrong."""
	lines = [line for line in (line.strip(" =\t\r") for line in text.splitlines()) if line] or [""]
	gist = re.sub(r"\d+", "#", f"{lines[0]} | {lines[-1]}")
	return md5(gist.encode()).hexdigest()[:8]


def alert_text(text: str, times: int, at: float) -> str:
	"""The DM. A long error loses its middle: Discord takes 2000 characters."""
	when = f"{times} times, last at" if times > 1 else "at"
	body = text.strip().replace("```", "'''")
	if len(body) > 1700:
		body = f"{body[:500]}\n[...]\n{body[-1150:]}"
	return f"⚠️ **Tuobot logged an error** {when} <t:{int(at)}:t>\n```\n{body}\n```\n-# The same error is DMed at most once an hour."


class ErrorAlerts:

	def __init__(self):
		self.waiting = {}  # kind -> text, for the next tick to send
		self.count = {}    # kind -> how often it happened since its last DM
		self.sent = {}     # kind -> when it was last DMed
		self.hello = False  # the "it's on" DM is still to be sent

	def note(self, text: str) -> None:
		"""Take note of a logged error. Called from inside log.error(), so it
		must stay this simple: no awaiting, no logging, nothing that can fail."""
		if ERROR_DM_USER_ID is None or text.startswith(_IGNORED):
			return
		kind = kind_of(text)
		self.count[kind] = self.count.get(kind, 0) + 1
		if time() - self.sent.get(kind, 0) >= QUIET_FOR:
			self.waiting.setdefault(kind, text)

	async def send_waiting(self) -> None:
		"""DM what's waiting."""
		if self.hello:
			self.hello = False
			await self._dm(
				"✅ **Error alerts are on.** When something goes wrong inside Tuobot, you'll get a DM like this one, "
				"at most once an hour for the same error."
			)
		waiting, self.waiting = self.waiting, {}
		for kind, text in waiting.items():
			now = time()
			lately = sum(1 for at in self.sent.values() if now - at < QUIET_FOR)
			if lately >= MAX_PER_HOUR:
				return  # still counted, and still in Railway's log
			message = alert_text(text, self.count.pop(kind, 1), now)
			if lately == MAX_PER_HOUR - 1:
				message += "\nThat's a lot of errors in one hour, so I'll stop DMing for a while. Railway's log has them all."
			self.sent[kind] = now
			await self._dm(message)

	async def _dm(self, text: str) -> None:
		"""Never raises, and never logs an error: that would come straight back here."""
		try:
			user = dc.get_user(ERROR_DM_USER_ID) or await dc.fetch_user(ERROR_DM_USER_ID)
			await user.send(text)
		except Exception as e:  # closed DMs, or Discord is down
			log.info(f"[error_alerts] couldn't DM the owner: {e!r}")

	def serialize(self) -> dict:
		"""For the saved state: only what still matters after a restart."""
		return {kind: int(at) for kind, at in self.sent.items() if time() - at < QUIET_FOR}

	def load(self, data) -> None:
		"""`data` is what serialize() saved, None if an older version saved the
		state. Errors from this boot may be waiting already: drop those DMed
		less than an hour ago, before the restart."""
		self.hello = data is None and ERROR_DM_USER_ID is not None
		self.sent.update(data or {})
		for kind in [k for k in self.waiting if time() - self.sent.get(k, 0) < QUIET_FOR]:
			del self.waiting[kind]


error_alerts = ErrorAlerts()
log.on_error = error_alerts.note


# Its own on_think handler: a step that fails on every tick of the main one in
# events.py would stop everything after it, this included.
@dc.event
async def on_think(frame_time):
	# bot_was_ready: logged in, and load() has run
	if (error_alerts.waiting or error_alerts.hello) and bot.bot_was_ready:
		# in the background: a slow Discord mustn't hold up the tick
		spawn(error_alerts.send_waiting(), name="error alerts")


@dc.event
async def on_error(event, *args, **kwargs):
	"""An exception in one of the bot's Discord event handlers (a chat message,
	a player going offline). nextcord only prints these; log them like the rest."""
	log.error(f"Error in {event}.\n{traceback.format_exc()}")
