from __future__ import annotations

__all__ = [
	'show_matches', 'show_teams', 'set_ready', 'sub_me', 'sub_auto', 'sub_for', 'put',
	'sub_force', 'pick', 'pick_by_id', 'report_admin', 'report', 'confirm_loss', 'report_manual',
	'force_checkin', 'swap_players', 'rematch'
]

from time import time
from nextcord import Member
from typing import List  # noqa: UP035
from functools import wraps

from core.database import db
from core.utils import find, get_nick, ok_embed

import bot
from bot.buttons import ConfirmLoss


def author_match(coro):
	"""Decorator: resolve the caller's active match on this channel and pass it in
	as the second argument, erroring if the caller isn't in one."""
	@wraps(coro)
	async def wrapper(ctx, *args, **kwargs):
		if (match := find(lambda m: m.qc == ctx.qc and ctx.author in m.players, bot.active_matches)) is None:
			raise bot.Exc.NotFoundError(ctx.qc.gt("You are not in an active match."))
		return await coro(ctx, match, *args, **kwargs)
	return wrapper


async def show_matches(ctx: bot.Context) -> None:
	"""List the active matches on this channel."""
	matches = [m for m in bot.active_matches if m.qc.id == ctx.qc.id]
	if len(matches):
		await ctx.reply("\n".join((m.print() for m in matches)))
	else:
		await ctx.reply(ctx.qc.gt("> no active matches"))


@author_match
async def show_teams(ctx: bot.Context, match: bot.Match) -> None:
	"""Show the current teams (draft or waiting-report state only)."""
	if match.state not in [bot.Match.DRAFT, bot.Match.WAITING_REPORT]:
		raise bot.Exc.MatchStateError('Match must be on draft or waiting report state.')
	await match.draft.print(ctx)


@author_match
async def set_ready(ctx: bot.Context, match: bot.Match, is_ready: bool = True) -> None:
	"""Ready up (or un-ready) the caller during check-in."""
	await match.check_in.set_ready(ctx, ctx.author, is_ready)
	# set_ready only edits the check-in board, so the slash interaction was
	# never answered and players saw "The application did not respond" even
	# though it worked. ignore() replies privately, and does nothing if the
	# check-in already answered (e.g. the draft board went out as the response).
	await ctx.ignore(ctx.qc.gt("✅ You're checked in.") if is_ready else ctx.qc.gt("⛔ You declined the check-in."))


@author_match
async def sub_me(ctx: bot.Context, match: bot.Match) -> None:
	"""Request a substitute for the caller."""
	await match.draft.sub_me(ctx, ctx.author)


@author_match
async def sub_auto(ctx: bot.Context, match: bot.Match) -> None:
	"""Auto-substitute the caller with the next available player."""
	await match.draft.sub_auto(ctx, ctx.author)


async def sub_for(ctx: bot.Context, player: Member) -> None:
	"""Substitute the caller in for another player who is in a match."""
	if (match := find(lambda m: m.qc == ctx.qc and player in m.players, bot.active_matches)) is None:
		raise bot.Exc.NotInMatchError(ctx.qc.gt("Specified user is not in a match."))
	await ctx.qc.check_allowed_to_add(ctx, ctx.author, queue=match.queue)
	await match.draft.sub_for(ctx, player, ctx.author)


async def _call_to_check_in(ctx: bot.Context, match: bot.Match, player: Member) -> None:
	"""Someone brought in during check-in still has to press Ready, and editing
	the board never pings anyone, so call them by name. (This also answers the
	slash command: /match sub_player during check-in only edited the board, so
	the mod saw "The application did not respond" although it had worked.)"""
	if match.state == match.CHECK_IN:
		await ctx.notice(ctx.qc.gt(
			"{player}, you're in the **{queue}** match now. Press **Ready** on the check-in message!"
		).format(player=player.mention, queue=match.queue.name))


async def sub_force(ctx: bot.Context, player1: Member, player2: Member) -> None:
	"""Substitute player1 out for player2 in the active match.

	player2 is treated as a FILL-IN: if the team wins, player2 gets normal
	gains. If the team loses, the rating penalty is redirected to player1
	(the original who was subbed out), since they're the one who committed
	to the match.
	"""
	ctx.check_perms(ctx.Perms.MODERATOR)

	if (match := find(lambda m: m.qc == ctx.qc and player1 in m.players, bot.active_matches)) is None:
		raise bot.Exc.NotFoundError(ctx.qc.gt(
			f"**{player1.display_name}** is not in any active match on this channel."
		))
	if any((player2 in m.players for m in bot.active_matches)):
		raise bot.Exc.InMatchError(ctx.qc.gt(
			f"**{player2.display_name}** is already in an active match."
		))

	# Capture player1's team index BEFORE the swap so we can redirect the
	# penalty to player1 if the team ends up losing.
	team_idx = next(
		(i for i, t in enumerate(match.teams[:2]) if player1 in t), None
	)

	await match.draft.sub_for(ctx, player1, player2, force=True)

	# Always register as fill-in: team loss → player1 takes the hit.
	if team_idx is not None:
		match.fill_subs[player2.id] = (player1.id, team_idx)
	await _call_to_check_in(ctx, match, player2)


@author_match
async def pick(ctx: bot.Context, match: bot.Match, players: List[Member]) -> None:  # noqa: UP006
	"""Captain picks one or more players for their team."""
	await match.draft.pick(ctx, ctx.author, players)


@author_match
async def pick_by_id(ctx: bot.Context, match: bot.Match, user_id: int) -> None:
	"""The draft board's pick menu: pick by user id (the menu sends ids)."""
	if (player := find(lambda p: p.id == user_id, match.teams[2])) is None:
		raise bot.Exc.NotFoundError(ctx.qc.gt("That player isn't in the unpicked list any more."))
	await match.draft.pick(ctx, ctx.author, [player])


async def put(ctx: bot.Context, match_id: int, player: Member, team_name: str) -> None:
	"""Put a player on Team A (teams[0]), Team B (teams[1]), or back to the unpicked pool.

	The slash command sends 'Team A', 'Team B', or 'Unpicked'. We translate
	into a team INDEX before forwarding so that duplicate Hogwarts house
	names (e.g. both teams renamed to Hufflepuff) can never be confused.
	"""
	ctx.check_perms(ctx.Perms.MODERATOR)
	if (match := find(lambda m: m.qc == ctx.qc and m.id == match_id, bot.active_matches)) is None:
		raise bot.Exc.NotFoundError(ctx.qc.gt("Could not find match with specified id. Check `/matches`."))

	# Resolve which target team / pool the player should end up in.
	if team_name == 'Team A':
		target_idx = 0
	elif team_name == 'Team B':
		target_idx = 1
	elif team_name.lower() == 'unpicked':
		target_idx = 2
	else:
		# Backwards-compat: try matching by name string
		target_idx = next(
			(i for i, t in enumerate(match.teams) if t.name.lower() == team_name.lower()),
			None
		)
		if target_idx is None:
			raise bot.Exc.SyntaxError(
				f"Unknown team '{team_name}'. Use Team A, Team B, or Unpicked."
			)

	# Direct manipulation — bypasses draft.put's name-lookup to guarantee
	# the right team is picked even when both teams share a Hogwarts name.
	target_team = match.teams[target_idx]

	# Player must already be in the match — check membership FIRST, then index,
	# otherwise .index() raises ValueError on teams the player isn't on.
	current_team = next((t for t in match.teams if player in t), None)
	if current_team is None:
		raise bot.Exc.NotFoundError(
			f"**{player.display_name}** is not in match {match_id}."
		)

	if current_team is target_team:
		await ctx.success(f"**{player.display_name}** is already in **{target_team.name}**.")
		return

	# Pull from old team, append to new team
	current_team.remove(player)
	target_team.append(player)

	# Confirmation first so the mod sees the result even if a state advance happens
	label = 'Unpicked' if target_idx == 2 else f"Team {'AB'[target_idx]} ({target_team.name})"
	await ctx.success(f"Moved **{player.display_name}** to **{label}**.")

	# If we just emptied the unpicked pool during DRAFT, advance the match
	# the same way a normal /pick would.
	if match.state == match.DRAFT and len(match.teams) > 2 and not match.teams[2]:
		await match.next_state(ctx)
		return

	# Otherwise refresh the visible embed so everyone sees the change
	if match.state == match.WAITING_REPORT:
		await match.final_message(ctx)
	elif match.state == match.DRAFT:
		await match.draft.print(ctx)


async def report_admin(ctx: bot.Context, match_id: int, winner_team: str | None = None, abort: bool = False) -> None:
	"""Moderator: report a match result (winner team, or a recorded abort) by id."""
	ctx.check_perms(ctx.Perms.MODERATOR)
	if (match := find(lambda m: m.qc == ctx.qc and m.id == match_id, bot.active_matches)) is None:
		raise bot.Exc.NotFoundError(ctx.qc.gt("Could not find match with specified id. Check `/matches`."))
	if winner_team is None and not abort:
		raise bot.Exc.SyntaxError(ctx.qc.gt("Please specify a team name or abort."))
	if abort:
		await match.record_abort(ctx)
	else:
		await match.report_win(ctx, winner_team)


@author_match
async def confirm_loss(ctx: bot.Context, match: bot.Match) -> None:
	"""The board's We lost button: check it's a captain of a match waiting for a
	result, then ask privately before reporting (a button is easy to misclick;
	typing /report loss is not)."""
	if match.state != match.WAITING_REPORT or match not in bot.active_matches:
		raise bot.Exc.MatchStateError(ctx.qc.gt("This match isn't waiting for a result."))
	if (team := find(lambda t: ctx.author in t[:1], match.teams[:2])) is None:
		raise bot.Exc.PermissionError(ctx.qc.gt("Only the team captains can report the result."))
	await ctx.ignore(
		content=ctx.qc.gt("Report a **loss** for **{team}**? This ends match {id}.").format(team=team.name, id=match.id),
		view=ConfirmLoss()
	)


@author_match
async def report(ctx: bot.Context, match: bot.Match, result: str) -> None:
	"""Report the caller's own match result: loss, draw, or abort."""
	if result == 'loss':
		await match.report_loss(ctx, ctx.author, draw_flag=0)
	elif result == 'abort':
		await match.report_loss(ctx, ctx.author, draw_flag=2)
	else:
		raise bot.Exc.ValueError("Invalid result value.")


async def report_manual(ctx: bot.Context, queue: str, winners: List[Member], losers: List[Member], aborted: bool = False) -> None:  # noqa: UP006
	"""Moderator: record a manual ranked result from explicit winner/loser lists."""
	ctx.check_perms(ctx.Perms.MODERATOR)
	if (q := find(lambda i: i.name.lower() == queue.lower(), ctx.qc.queues)) is None:
		raise bot.Exc.SyntaxError(f"Queue '{queue}' not found on the channel.")
	if any((winners.count(p) != 1 or p in losers for p in winners)):
		raise bot.Exc.ValueError(f"Teams can not contain duplicate players.")  # noqa: F541
	if any((losers.count(p) != 1 or p in winners for p in losers)):
		raise bot.Exc.ValueError(f"Teams can not contain duplicate players.")  # noqa: F541
	if not len(winners) or not len(losers):
		raise bot.Exc.ValueError(f"Teams can not be empty.")  # noqa: F541
	await q.fake_ranked_match(ctx, winners, losers, aborted=aborted)


async def force_checkin(ctx: bot.Context, match_id: int) -> None:
	"""Admin command: forcefully check in all players in a match's check-in phase."""
	ctx.check_perms(ctx.Perms.ADMIN)
	if (match := find(lambda m: m.qc == ctx.qc and m.id == match_id, bot.active_matches)) is None:
		raise bot.Exc.NotFoundError(ctx.qc.gt("Could not find match with specified id. Check `/matches`."))
	if match.state != bot.Match.CHECK_IN:
		raise bot.Exc.MatchStateError(ctx.qc.gt("Match is not in the check-in phase."))

	# ── Block during an active standby race ───────────────────────────────
	# When standby players have been pulled in (at 2/3 of check-in), the roster
	# is temporarily bigger than the queue size and players are RACING to ready
	# up — first to react wins the open slot (see bot/match/standby.py).
	# force_checkin marks everyone ready at once, which collapses that race
	# nondeterministically and can advance the WRONG player into the draft
	# while bouncing a legitimate standby racer back to the queue.
	# The roster being larger than queue_size is the precise signal that a
	# standby race is in progress; standby_pulled is a secondary guard.
	queue_size = match.queue.cfg.size
	standby_race_active = (
		len(match.players) > queue_size
		or getattr(match.check_in, 'standby_pulled', False)
		and any(p not in match.check_in.ready_players for p in match.players)
		and len(getattr(match.queue, 'standby', []) or []) > 0
	)
	if standby_race_active:
		raise bot.Exc.MatchStateError(ctx.qc.gt(
			"Can't force check-in during an active standby race \u2014 players are "
			"competing to ready up for the open slot(s). Wait for the race to "
			"resolve, or use `/match sub_player` / `/swap` to set the roster "
			"manually."
		))

	# Mark all players as ready and advance the match
	for player in match.players:
		match.check_in.ready_players.add(player)

	await match.check_in.refresh(bot.SystemContext(ctx.qc))
	await ctx.success(ctx.qc.gt("All players have been force checked in."))


async def swap_players(ctx: bot.Context, player1: Member, player2: Member) -> None:
	"""Swap two players. Auto-detects mode:

	Mode A — Both players in the same active match:
	   Swap their positions across teams (or move one in/out of unpicked pool).
	   No rating side-effects.

	Mode B — One player is in an active match, the other is NOT in any match:
	   Bring the outsider in (out of any queue they're in, on any channel), send
	   the insider out. During check-in the outsider starts not ready. Clean
	   swap, no penalty redirect (use /match sub_player for the
	   penalty-on-original semantics).

	Mode C — Neither is in any match (both are just queued/idle):
	   Swap their positions in the queue if both are queued, otherwise error.
	"""
	ctx.check_perms(ctx.Perms.MODERATOR)

	if player1.id == player2.id:
		raise bot.Exc.ValueError(ctx.qc.gt("Cannot swap a player with themselves."))

	# Resolve which active matches each player is in (channel-scoped)
	m1 = find(lambda m: m.qc == ctx.qc and player1 in m.players, bot.active_matches)
	m2 = find(lambda m: m.qc == ctx.qc and player2 in m.players, bot.active_matches)

	# ── Mode A: both in the same match → swap team positions ──────────────
	if m1 is not None and m2 is not None:
		if m1 is not m2:
			raise bot.Exc.ValueError(ctx.qc.gt(
				"Players are in different matches \u2014 swap not possible."
			))
		match = m1
		if match.state not in (match.DRAFT, match.WAITING_REPORT):
			raise bot.Exc.MatchStateError(ctx.qc.gt(
				"Swap is only available during the draft or waiting-report phase."
			))

		# Find each player's location across ALL team slots (incl. unpicked pool)
		loc1 = next(((t, t.index(player1)) for t in match.teams if player1 in t), None)
		loc2 = next(((t, t.index(player2)) for t in match.teams if player2 in t), None)
		if loc1 is None or loc2 is None:
			raise bot.Exc.NotFoundError(ctx.qc.gt(
				"Could not locate both players in the match."
			))
		if loc1[0] is loc2[0]:
			raise bot.Exc.ValueError(ctx.qc.gt(
				f"**{get_nick(player1)}** and **{get_nick(player2)}** are already on the same team."
			))

		t1, i1 = loc1
		t2, i2 = loc2
		t1[i1] = player2
		t2[i2] = player1

		if match.state == match.WAITING_REPORT:
			await match.final_message(ctx)
		else:
			await match.draft.print(ctx)

		await ctx.success(
			f"Swapped **{get_nick(player1)}** \u2194 **{get_nick(player2)}** within the match."
		)
		return

	# ── Mode B: one in a match, the other free → bring outsider in ────────
	if (m1 is None) != (m2 is None):
		match    = m1 or m2
		insider  = player1 if m1 is not None else player2
		outsider = player2 if m1 is not None else player1

		# Outsider must NOT be in any other match
		if any(outsider in m.players for m in bot.active_matches):
			raise bot.Exc.InMatchError(ctx.qc.gt(
				f"**{outsider.display_name}** is already in an active match."
			))

		# The same path as /match sub_player, minus its penalty redirect. This
		# used to edit the team list by hand, which missed two things: a player
		# who had already pressed Ready stayed ready and played anyway while the
		# outsider went to the queue, and an outsider queued on another channel
		# stayed queued there and could be pulled into a second match.
		await match.draft.sub_for(ctx, insider, outsider, force=True)
		await _call_to_check_in(ctx, match, outsider)

		await ctx.success(
			f"Swapped **{get_nick(insider)}** \u2194 **{get_nick(outsider)}** "
			"(outside player brought in, no penalty redirect)."
		)
		return

	# ── Mode C: neither in a match → swap queue positions ─────────────────
	swapped_in_queue = False
	for q in ctx.qc.queues:
		if q.is_added(player1) and q.is_added(player2):
			i1 = q.queue.index(player1)
			i2 = q.queue.index(player2)
			q.queue[i1], q.queue[i2] = q.queue[i2], q.queue[i1]
			swapped_in_queue = True

	if swapped_in_queue:
		await ctx.success(
			f"Swapped queue positions of **{get_nick(player1)}** \u2194 **{get_nick(player2)}**."
		)
		return

	raise bot.Exc.NotFoundError(ctx.qc.gt(
		"Neither player is in an active match, and they\u2019re not both queued together. "
		"Nothing to swap."
	))


# Rematch offers waiting for the other player: {both player ids: (who asked, when)}
_rematch_offers: dict[frozenset, tuple] = {}
_REMATCH_WINDOW = 5 * 60


async def rematch(ctx: bot.Context, match_id: int | None) -> None:
	"""The Rematch button under a 1v1 result. The first player to press it asks
	the other. When that one presses it too, within 5 minutes, their next match
	starts at once: both were just here, so both are checked in already."""
	row = await db.select_one(['queue_id'], 'qc_matches', where={'match_id': match_id, 'channel_id': ctx.qc.id})
	queue = find(lambda q: q.id == row['queue_id'], ctx.qc.queues) if row else None
	pair = frozenset(r['user_id'] for r in await db.select(['user_id'], 'qc_player_matches', where={'match_id': match_id}))
	if queue is None or len(pair) != 2:
		raise bot.Exc.NotFoundError(ctx.qc.gt("That match can't be replayed. Press **Join** to queue instead."))
	if ctx.author.id not in pair:
		raise bot.Exc.PermissionError(ctx.qc.gt("Only the two players of that match can ask for a rematch."))
	other = ctx.channel.guild.get_member(next(i for i in pair if i != ctx.author.id))
	if other is None:
		raise bot.Exc.NotFoundError(ctx.qc.gt("Your opponent isn't on this server anymore."))

	# The same rules as joining the queue: not banned, not in a match already.
	await ctx.qc.check_allowed_to_add(ctx, ctx.author, queue=queue)
	try:
		await ctx.qc.check_allowed_to_add(ctx, other, queue=queue)
	except bot.Exc.PubobotException:
		raise bot.Exc.MatchStateError(ctx.qc.gt(
			"{player} can't play right now: they're in another match, or not allowed to queue."
		).format(player=get_nick(other))) from None

	# Nothing is awaited from here to the start, so two presses can't cross.
	now = time()
	for key in [k for k, (_, at) in _rematch_offers.items() if now - at > _REMATCH_WINDOW]:
		del _rematch_offers[key]
	asked_by, _ = _rematch_offers.get(pair, (None, None))
	if asked_by == ctx.author.id:
		await ctx.ignore(embed=ok_embed(ctx.qc.gt("Waiting for {player} to press **Rematch** too.").format(player=other.mention)))
	elif asked_by is None:
		_rematch_offers[pair] = (ctx.author.id, now)
		await ctx.notice(ctx.qc.gt(
			"🔁 {other}, **{player}** wants a rematch! Press **Rematch** on the result within 5 minutes to accept."
		).format(other=other.mention, player=get_nick(ctx.author)))
	else:
		del _rematch_offers[pair]
		bot.auto_ready.update(dict.fromkeys(pair, now + 60))
		await queue.start(ctx, players=[other, ctx.author])
		await ctx.notice(ctx.qc.gt("🔁 Rematch on: {p1} vs {p2}!").format(p1=other.mention, p2=ctx.author.mention))
