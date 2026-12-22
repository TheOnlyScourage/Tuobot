# -*- coding: utf-8 -*-
"""The daily queue clear: every queue in every queue channel is emptied at
constants.QUEUE_CLEAR_HOUR local time in constants.QUEUE_CLEAR_TIMEZONE
(4:00 AM Central, DST-aware), with a one-line notice in each channel where
someone was actually removed.

Ticked from events.on_think like the other jobs. The next firing is computed
through the local calendar (bot/queues/daily_clear_rules.next_clear_after) so
a restart never fires a clear retroactively and DST can't skew the hour. The
clear itself mirrors QueueChannel.remove_members' bookkeeping — pop from every
queue AND the standby list, cancel expire timers, drop emptied queues from
bot.active_queues — but deliberately posts its own single notice instead of
the per-player "removed from all queues" lines. Active matches are untouched.

It also resets everyone's offline immunity (/allow_offline, Dec 2026), so each
day starts fresh: immunity lasts until the next match, and a player who never
got one used to carry it into the next day.
"""
from __future__ import annotations

from datetime import datetime, timezone

from core.console import log

import bot
from bot.constants import QUEUE_CLEAR_HOUR, QUEUE_CLEAR_TIMEZONE
from bot.queues.daily_clear_rules import next_clear_after


def _channel_label(qc) -> str:
	"""Channel name for log lines (stored in the channel config by
	QueueChannel.update_info), falling back to the id."""
	try:
		return qc.cfg.cfg_info.get('channel_name') or str(qc.id)
	except Exception:
		return str(qc.id)


class DailyClear:
	def __init__(self):
		self.next_at: float | None = None  # unix seconds; armed lazily on the first tick

	def _arm(self, now_utc: datetime) -> None:
		self.next_at = next_clear_after(now_utc, QUEUE_CLEAR_HOUR, QUEUE_CLEAR_TIMEZONE).timestamp()
		log.info(f"[daily_clear] next queue clear at {datetime.fromtimestamp(self.next_at, timezone.utc)} UTC")

	async def think(self, frame_time: int) -> None:
		"""Frame tick: arm on first call; when the scheduled time passes, clear
		and re-arm for tomorrow. Best-effort by design rule — a failure logs
		and the job re-arms rather than retrying every second."""
		if self.next_at is None:
			self._arm(datetime.now(timezone.utc))
			return
		if frame_time < self.next_at:
			return
		# Re-arm from the instant we were SCHEDULED for, not the wall clock:
		# next_clear_after is "strictly after", so this is deterministically
		# tomorrow 4:00 AM regardless of tick jitter around the boundary.
		self._arm(datetime.fromtimestamp(self.next_at, timezone.utc))
		try:
			await self.clear_all()
		except Exception as e:
			log.error(f"[daily_clear] clear failed: {e}")

	async def clear_all(self) -> None:
		"""Empty every queue (and standby list) in every queue channel. Each
		channel is handled on its own, so one failure is logged and the rest
		still get cleared.

		History: the Oct 2026 version logged `qc.channel.name`, but QueueChannel
		has no `.channel` attribute (the test stand-in did). Every morning it
		emptied the first busy channel, then crashed: no notice, and no other
		channel was cleared. tests/test_daily_clear.py now checks every
		attribute read here against the real class."""
		for qc in list(bot.queue_channels.values()):
			try:
				removed = self._clear_channel(qc)
			except Exception as e:
				log.error(f"[daily_clear] clearing channel {qc.id} failed: {e}")
				continue
			if not removed:
				continue
			log.info(f"[daily_clear] #{_channel_label(qc)}: removed {len(removed)} player(s)")
			try:
				ctx = bot.SystemContext(qc)
				await ctx.notice(qc.topic)
				await ctx.notice(qc.gt(
					"🧹 Daily {hour}:00 AM queue reset — {n} player(s) removed. Re-add to keep playing!"
				).format(hour=QUEUE_CLEAR_HOUR, n=len(removed)))
			except Exception as e:
				log.error(f"[daily_clear] notice failed for channel {qc.id}: {e}")

		try:
			self._reset_offline_immunity()
		except Exception as e:
			log.error(f"[daily_clear] resetting offline immunity failed: {e}")

	@staticmethod
	def _reset_offline_immunity() -> None:
		"""End everyone's offline immunity, so each day starts fresh. Players
		whose match is still checking in keep theirs: a failed check-in puts
		them back in the queue with it, and completing one ends it anyway
		(CheckIn._finish). Past check-in nobody is spared: someone mid-1v1 only
		still has it for a 6v6 queue that this sweep just emptied."""
		checking_in = {
			p.id for m in bot.active_matches if m.state in (m.INIT, m.CHECK_IN) for p in m.players
		}
		dropped = [uid for uid in bot.allow_offline if uid not in checking_in]
		if not dropped:
			return
		bot.allow_offline[:] = [uid for uid in bot.allow_offline if uid in checking_in]
		log.info(f"[daily_clear] reset offline immunity for {len(dropped)} player(s)")

	@staticmethod
	def _clear_channel(qc) -> list:
		"""Pop everyone from this channel's queues; return the distinct members
		removed (empty when nothing was queued)."""
		members = {}
		for q in qc.queues:
			for m in list(q.queue) + list(q.standby):
				members.setdefault(m.id, m)
		if not members:
			return []
		for q in qc.queues:
			q.pop_members(*members.values())
			if q in bot.active_queues and not q.length:
				bot.active_queues.remove(q)
		for m in members.values():
			bot.expire.cancel(qc, m)
		return list(members.values())


daily_clear = DailyClear()
