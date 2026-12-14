from __future__ import annotations

__all__ = ['expire', 'allow_offline', 'auto_ready', 'switch_dms', 'cointoss', 'set_nick']

from time import time
from datetime import timedelta
from random import randint

from nextcord import DiscordException

from core.utils import seconds_to_str, ok_embed, parse_duration
from core.database import db

import bot

MAX_EXPIRE_TIME = timedelta(hours=12)
AUTO_READY_DEFAULT = timedelta(minutes=10)
_AUTO_READY_OFF = ('off', 'cancel', 'stop', '0')

# (default_expire used to live here too; it never had a command.)


async def allow_offline(ctx: bot.Context) -> None:
	"""/allow_offline and the Allow offline button under every queue update:
	switch the caller's offline immunity (going offline or idle won't remove
	them from the queues) until their next match, or the daily queue reset
	(bot/queues/daily_clear.py). Answered privately."""
	user_id = ctx.author.id
	if user_id in bot.allow_offline:
		bot.allow_offline.remove(user_id)
		msg = "Your offline immunity is **off**."
	else:
		bot.allow_offline.append(user_id)
		msg = "Your offline immunity is **on** until the next match or the daily queue reset."
	await ctx.ignore(embed=ok_embed(msg))


async def auto_ready(ctx: bot.Context, duration: str | None = None, toggle: bool = False) -> None:
	"""/auto_ready and the Auto ready button under every queue update: check
	the caller in to their next match automatically, for `duration` (10 minutes
	by default, never past the queue's max_auto_ready). 'off' switches it off,
	and so does the button (toggle=True) when it's already on. Answered
	privately."""
	user_id = ctx.author.id
	if (toggle and user_id in bot.auto_ready) or (duration and duration.strip().lower() in _AUTO_READY_OFF):
		bot.auto_ready.pop(user_id, None)
		await ctx.ignore(embed=ok_embed("Auto-ready is **off**."))
		return

	limit = ctx.qc.cfg.max_auto_ready or None
	if duration:
		try:
			parsed = parse_duration(duration)
		except ValueError:
			parsed = None
		# 'inf' parses to the int 0, not a timedelta, and used to crash here.
		if not isinstance(parsed, timedelta) or not parsed:
			raise bot.Exc.ValueError("Invalid duration format. Try: 10m, 1h, 01:30:00 — or off.")
		seconds = parsed.total_seconds()
		if limit and seconds > limit:
			raise bot.Exc.ValueError(
				f"Auto ready limit is {timedelta(seconds=int(limit))}. Use a shorter duration."
			)
	else:
		# The default (and the button) fits under the queue's limit instead of erroring.
		seconds = min(AUTO_READY_DEFAULT.total_seconds(), limit or AUTO_READY_DEFAULT.total_seconds())

	bot.auto_ready[user_id] = time() + seconds
	msg = f"During next **{timedelta(seconds=int(seconds))}** your match participation will be confirmed automatically."
	if toggle:
		msg += "\nPress **Auto ready** again to turn it off."
	await ctx.ignore(embed=ok_embed(msg))


async def expire(ctx: bot.Context, duration: timedelta | None = None) -> None:
	"""Set or report the caller expire timer (time until auto-removal from queues)."""
	if not duration:
		if task := bot.expire.get(ctx.qc, ctx.author):
			await ctx.reply(ctx.qc.gt("You have {duration} expire time left.").format(
				duration=seconds_to_str(task.at - int(time()))
			))
			return
		await ctx.reply(ctx.qc.gt("You don't have an expire timer set right now."))
		return

	if duration > MAX_EXPIRE_TIME:
		raise bot.Exc.ValueError(ctx.qc.gt("Expire time must be less than {time}.".format(
			time=MAX_EXPIRE_TIME.__str__()
		)))

	bot.expire.set(ctx.qc, ctx.author, duration.total_seconds())
	await ctx.success(ctx.qc.gt("Set your expire time to {duration}.").format(
		duration=duration.__str__()
	))


async def switch_dms(ctx: bot.Context) -> None:
	"""Toggle the caller DM notifications on or off."""
	data = await db.select_one(('allow_dm',), 'players', where={'user_id': ctx.author.id})
	if data:
		allow_dm = 1 if data['allow_dm'] == 0 else 0
		await db.update('players', {'allow_dm': allow_dm}, keys={'user_id': ctx.author.id})
	else:
		allow_dm = 0
		await db.insert('players', {'allow_dm': allow_dm, 'user_id': ctx.author.id})

	if allow_dm:
		await ctx.success(ctx.qc.gt("Your DM notifications is now turned on."))
	else:
		await ctx.success(ctx.qc.gt("Your DM notifications is now turned off."))


async def cointoss(ctx: bot.Context, side: str | None = None) -> None:
	"""Flip a coin; the caller may call heads or tails."""
	pick = 0
	if side in ["tails", ctx.qc.gt("tails")]:
		pick = 1

	result = randint(0, 1)
	if pick == result:
		await ctx.reply(ctx.qc.gt("{member} won, its **{side}**!").format(
			member=ctx.author.mention, side=ctx.qc.gt(["heads", "tails"][result])
		))
	else:
		await ctx.reply(ctx.qc.gt("{member} lost, its **{side}**!").format(
			member=ctx.author.mention, side=ctx.qc.gt(["heads", "tails"][result])
		))


async def set_nick(ctx: bot.Context, nick: str) -> None:
	"""Set the caller's nickname, with the [rating] prefix when this channel
	shows ratings in nicknames (the `rating_nicks` setting).

	It used to look the rating up with the player's own id as the CHANNEL id,
	which never matched, so every nick came out as the default rating until
	the player's next ranked match rewrote it."""
	from bot.queue_channel import _build_rated_nick
	data = await db.select_one(
		['rating'], 'qc_players',
		where={'channel_id': ctx.qc.rating.channel_id, 'user_id': ctx.author.id}
	)
	rating = data['rating'] if data and data['rating'] is not None else ctx.qc.rating.init_rp
	new_nick = _build_rated_nick(rating, nick) if ctx.qc.cfg.rating_nicks else nick[:32]
	try:
		await ctx.author.edit(nick=new_nick)
	except DiscordException:  # the server owner, or anyone ranked above the bot
		raise bot.Exc.PermissionError(ctx.qc.gt("I'm not allowed to change your nickname here."))
	await ctx.ignore(ctx.qc.gt("Done."))
