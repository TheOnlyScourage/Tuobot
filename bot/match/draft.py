# -*- coding: utf-8 -*-
"""Draft/pick stage controller for a match."""
from __future__ import annotations

from typing import TYPE_CHECKING

import bot
from core.utils import find, get_nick
from nextcord import DiscordException

from bot.buttons import DraftPickMenu, maybe
from bot.buttons_rules import pick_options
from .captain_selection import get_quidditch_roles
from .subbing import pick_available

if TYPE_CHECKING:
	from nextcord import Member


class Draft:
	"""Manages the draft stage: captains claim or relinquish team slots, then
	alternately pick from the unpicked pool (teams[2]) following pick_order,
	with automatic last-picks when one team's remaining turns cover the pool.
	Also handles substitutions (sub_me / sub_for / sub_auto) across the CHECK_IN,
	DRAFT, and WAITING_REPORT stages. (/match put moves players itself, in
	bot/commands/matches.py.) All state is mutated on the shared Match object
	(self.m).

	pick_order is stored as team indices (0/1) translated from the config's
	letter form via pick_steps; e.g. "abba" -> [0, 1, 1, 0].
	"""

	# Maps the config's captain-letter pick order ("a"/"b") to team indices.
	pick_steps = {
		"a": 0,
		"b": 1
	}

	def __init__(self, match: bot.Match, pick_order: str | None):
		"""Translate pick_order into team indices and, for draft-mode configs,
		append the DRAFT state to the match's state sequence."""
		self.m = match
		self.pick_order = [self.pick_steps[i] for i in pick_order] if pick_order else []
		self.sub_queue = []

		if self.m.cfg['pick_teams'] == "draft":
			self.m.states.append(self.m.DRAFT)

	async def _refresh_ratings(self) -> None:
		"""Rebuild self.m.ratings from the current roster. Call after any roster
		change (put/sub) so downstream matchmaking and rating math see correct
		ELOs."""
		self.m.ratings = {
			p['user_id']: p['rating']
			for p in await self.m.qc.rating.get_players((p.id for p in self.m.players))
		}

	async def start(self, ctx: bot.Context) -> None:
		"""Entry point for the draft stage: announce the Snitch flip, then
		render the initial board."""
		await self._announce_snitch_flip(ctx)
		await self.refresh(ctx)

	async def _announce_snitch_flip(self, ctx: bot.Context) -> None:
		"""🟡 Post the golden-snitch coin-toss embed naming who drafts first.
		The flip itself already happened (Match.new shuffles the captains at
		creation); this is purely the ceremony. Best-effort: a failed embed
		never blocks the draft — it logs instead."""
		if len(self.m.captains) < 2 or not self.pick_order:
			return
		try:
			await ctx.notice(embed=self.m.embeds.snitch_flip(first_team=self.pick_order[0]))
		except Exception as e:
			bot.log.error(f"[snitch] flip embed failed for match {self.m.id}: {e}")

	def picking_captain(self) -> Member | None:
		"""The captain whose turn it is, mirroring pick()'s turn rule (None when
		the draft is over or the last pick is automatic)."""
		if self.m.state != self.m.DRAFT or not len(self.m.teams[2]):
			return None
		pick_step = max(0, len(self.m.teams[0]) + len(self.m.teams[1]) - 2)
		if pick_step >= len(self.pick_order) - 1:
			return None
		team = self.m.teams[self.pick_order[pick_step]]
		return team[0] if len(team) else None

	def pick_menu(self) -> DraftPickMenu | None:
		"""The pick menu for the board: the unpicked players, each with their
		rating and position(s), while a captain is on the clock (nothing to pick
		otherwise)."""
		if self.picking_captain() is None or not len(self.m.teams[2]):
			return None
		options = pick_options(
			self.m.teams[2], get_nick, self.m.ratings if self.m.ranked else None, positions_of=get_quidditch_roles
		)
		more = len(self.m.teams[2]) - len(options)
		placeholder = self.m.gt("Captain: pick a player") if not more else self.m.gt(
			"Captain: pick a player ({n} more with /pick)"
		).format(n=more)
		return DraftPickMenu(options, placeholder=placeholder)

	async def print(self, ctx: bot.Context) -> None:
		"""Render the draft board embed with the pick menu, pinging the captain on
		the clock (a mention only notifies from the message text, not from inside
		the embed)."""
		captain = self.picking_captain()
		content = self.m.gt("{captain}, your pick!").format(captain=captain.mention) if captain else None
		try:
			await ctx.notice(content=content, embed=self.m.embeds.draft(), **maybe(self.pick_menu()))
		except DiscordException as e:
			# Don't crash the match on a failed embed (rate limit / perms), but
			# surface it in the Railway logs rather than swallowing silently.
			bot.log.error(f"Draft.print failed for match {self.m.id}: {e}")

	async def refresh(self, ctx: bot.Context) -> None:
		"""Redraw the board or advance the state machine: reprint while not in
		DRAFT, or while players remain unpicked and any team is still short;
		once the pool empties and teams are full, advance to the next state."""
		if self.m.state != self.m.DRAFT:  # noqa: SIM114
			await self.print(ctx)
		elif len(self.m.teams[2]) and any((len(t) < self.m.cfg['team_size'] for t in self.m.teams)):
			await self.print(ctx)
		else:
			await self.m.next_state(ctx)

	async def pick(self, ctx: bot.Context, author: Member, players: list[Member]) -> None:
		"""Captain picks one or more players from the unpicked pool, enforcing
		pick_order turn-taking. When one team's remaining turns cover the rest
		of the pool, the last picks are auto-assigned."""
		# State and captaincy don't change mid-loop, so validate once up front.
		if self.m.state != self.m.DRAFT:
			raise bot.Exc.MatchStateError(self.m.gt("The match is not on the draft stage."))
		elif (team := find(lambda t: author in t[:1], self.m.teams[:2])) is None:
			raise bot.Exc.PermissionError(self.m.gt("You are not a captain."))

		for player in players:
			pick_step = max(0, (len(self.m.teams[0]) + len(self.m.teams[1]) - 2))
			# picker_team is None on the final step, which intentionally disables the
			# turn check below (the last pick is forced / handled by auto last-pick).
			picker_team = self.m.teams[self.pick_order[pick_step]] if pick_step < len(self.pick_order) - 1 else None

			if picker_team is not None and picker_team is not team:
				raise bot.Exc.PermissionError(self.m.gt("Not your turn to pick."))
			elif player not in self.m.teams[2]:
				raise bot.Exc.NotFoundError(self.m.gt("Specified player not in the unpicked list."))

			self.m.teams[2].remove(player)
			team.append(player)

			# auto last-pick rest of the players if possible
			# if rest of pick_order covers the unpicked list
			if len(self.m.teams[2]) and len(self.pick_order[pick_step+1:]) >= len(self.m.teams[2]):  # noqa: SIM102
				# if rest of pick_order is a single team
				if len(set(self.pick_order[pick_step+1:])) == 1:
					picker_team = self.m.teams[self.pick_order[pick_step+1]]
					picker_team.extend(self.m.teams[2])
					self.m.teams[2].clear()

		await self.refresh(ctx)

	async def sub_me(self, ctx: bot.Context, author: Member) -> None:
		"""Toggle whether the caller is listed as looking for a substitute."""
		if self.m.state not in [self.m.DRAFT, self.m.WAITING_REPORT]:
			raise bot.Exc.MatchStateError(self.m.gt("The match must be on the draft or waiting report stage."))

		if author in self.sub_queue:
			self.sub_queue.remove(author)
			await ctx.success(self.m.gt("You have stopped looking for a substitute."))
		else:
			self.sub_queue.append(author)
			await ctx.success(self.m.gt("You are now looking for a substitute."))

	async def sub_for(self, ctx: bot.Context, player1: Member, player2: Member, force: bool = False) -> None:
		"""Swap player1 out for player2 on their team (force skips the
		looking-for-sub check), updating the roster, players list, sub queue,
		and ratings, then refresh the stage-appropriate view."""
		if self.m.state not in [self.m.CHECK_IN, self.m.DRAFT, self.m.WAITING_REPORT]:
			raise bot.Exc.MatchStateError(self.m.gt("The match must be on the check-in, draft or waiting report stage."))
		elif not force and player1 not in self.sub_queue:
			raise bot.Exc.PermissionError(self.m.gt("Specified player is not looking for a substitute."))

		self._swap_in(player1, player2)
		# Off this channel's queues in the same instant, before anything is
		# waited for: the last Ready can end a race for the spots right now, and
		# if player2 is one too many they go back on standby. Taking them off
		# the queues after that left them with nothing (Dec 2026).
		await self.m.qc.remove_members(player2, ctx=ctx)
		await self._refresh_ratings()
		if player2 in self.m.players:
			await bot.remove_players(player2, reason="pickup started", skip=self.m.qc)

		if self.m.state == self.m.CHECK_IN:
			# Was refresh() with no ctx: a TypeError AFTER the swap, so the
			# caller never recorded the fill-in penalty and the board went stale.
			await self.m.check_in.refresh(ctx)
		elif self.m.state == self.m.WAITING_REPORT:
			await self.m.final_message(ctx)
		else:
			await self.print(ctx)

	def _swap_in(self, player1: Member, player2: Member) -> None:
		"""Put player2 exactly where player1 was: same team slot (captain slot
		included), the roster, the check-in state and the game-code prompts.
		player2 starts NOT ready.
		Leaving player1 in the ready set let the standby race finalizer seat
		them again, after which every draft board render crashed."""
		team = find(lambda t: player1 in t, self.m.teams)
		if team is not None:
			team[team.index(player1)] = player2
		self.m.players.remove(player1)
		self.m.players.append(player2)
		if player1 in self.m.captains:
			self.m.captains[self.m.captains.index(player1)] = player2
		if player1 in self.sub_queue:
			self.sub_queue.remove(player1)
		ci = self.m.check_in
		ci.ready_players.discard(player1)
		ci.discarded_players.discard(player1)
		if player1 in ci.ready_order:
			ci.ready_order.remove(player1)
		if self.m.party_code:
			self.m.party_code.replace_player(player1, player2)

	async def sub_auto(self, ctx: bot.Context, author: Member) -> None:
		"""Substitute the caller with the next available queued player, who takes
		the caller's exact slot. It used to re-run matchmaking on everyone: one
		unpicked player's /subauto auto-drafted the whole lobby, replaced both
		captains and skipped straight to the report stage (Nov 2026 audit)."""
		if self.m.state not in [self.m.DRAFT, self.m.WAITING_REPORT]:
			raise bot.Exc.MatchStateError(self.m.gt("The match must be on the draft or waiting report stage."))

		# Grab the next queued player who isn't already committed to another
		# active match. busy_ids spans every active match, so it also excludes
		# this match's own players (the caller included).
		busy_ids = {p.id for m in bot.active_matches for p in m.players}
		candidate = pick_available(self.m.queue.queue, busy_ids)
		if candidate is None:
			raise bot.Exc.NotFoundError(self.m.gt("There are no available players in the queue to substitute in."))

		self._swap_in(author, candidate)
		await self._refresh_ratings()

		# Pull the candidate out of the queue and expire timers, like /subfor.
		await self.m.qc.remove_members(candidate, ctx=ctx)
		await bot.remove_players(candidate, reason="pickup started")

		await ctx.notice(self.m.gt("{old} was substituted by {new}, who takes their place.").format(
			old=author.mention, new=candidate.mention
		))

		if self.m.state == self.m.WAITING_REPORT:
			await self.m.final_message(ctx)
		else:
			await self.refresh(ctx)
