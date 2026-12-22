from __future__ import annotations

from typing import TYPE_CHECKING

import random

from bot.constants import (
	HOUSE_EMOJIS, get_rank_emoji as _rank_emoji,
	MATCH_COLOUR_CHECK_IN, MATCH_COLOUR_DRAFT, MATCH_COLOUR_LIVE,
	SNITCH_FLIP_LINES,
)
from nextcord import Embed, Colour, Streaming, Member
from core.client import dc
from core.utils import get_nick, join_and

if TYPE_CHECKING:
	import bot

# Rank emoji lookup — duplicated here to avoid circular import with match.py


# House emblems — keyed by house name (as set by _assign_house_names in match.py)
# HOUSE_EMOJIS centralized in bot/constants.py — imported below


def _house_team_label(team, avg_rating: int | None = None, ranked: bool = False) -> str:
	"""Return the team header: {house_emoji} HOUSENAME (N) {rank_emoji} 〈avg〉
	Falls back to the default emoji + team name for non-house teams."""
	house_emoji = HOUSE_EMOJIS.get(team.name, '')
	if house_emoji:
		label = f"{house_emoji} **{team.name} ({team.idx + 1})**"
	else:
		label = f"{team.emoji} \u200b **{team.name}**"
	if ranked and avg_rating is not None:
		label += f" {_rank_emoji(avg_rating)} \u3008{avg_rating}\u3009"
	return label


class Embeds:
	""" This class generates discord embeds for various match states """

	def __init__(self, match: bot.Match):
		"""Bind this embed generator to a match. The footer is built lazily via
		_make_footer() so a season number stashed later (in Match.new) is included."""
		self.m = match
		self._icon_url = dc.user.avatar.with_size(32).url if dc.user.avatar else None
		self.footer = self._make_footer()

	def _make_footer(self) -> dict:
		"""Build the footer dict. Includes 'Season N' if match.season_number is set."""
		text = f"Match id: {str(self.m.id).zfill(6)}"
		season = getattr(self.m, 'season_number', None)
		if season:
			text += f"  \u2022  Season {season}"
		return dict(text=text, icon_url=self._icon_url)

	def _player_line(self, p: Member) -> str:
		"""Return '{rank_emoji} 〈{rating}〉 {mention}' — rank/rating first, name last."""
		rating = self.m.ratings.get(p.id)
		if rating is not None and self.m.ranked:
			return f"{_rank_emoji(rating)} 〈{rating}〉 {p.mention}"
		return p.mention

	def _ranked_nick(self, p: Member) -> str:
		"""Draft stage player label — custom rank emoji + name in code span."""
		if self.m.ranked:
			rating = self.m.ratings.get(p.id)
			emoji = _rank_emoji(rating) if rating is not None else ''
			return f'{emoji}`{get_nick(p)}`'
		return f'`{get_nick(p)}`'

	def check_in(self, not_ready: list[Member]) -> Embed:
		"""Build the check-in stage embed: the waiting-on list plus ready/abort instructions."""
		embed = Embed(
			colour=Colour(MATCH_COLOUR_CHECK_IN),
			title=self.m.gt("__**{queue}** is now on the check-in stage!__").format(
				queue=self.m.queue.name[0].upper()+self.m.queue.name[1:]
			)
		)
		embed.add_field(
			name=self.m.gt("Waiting on:"),
			value="\n".join((f" \u200b {'❌ ' if p in self.m.check_in.discarded_players else ''}<@{p.id}>" for p in not_ready)),
			inline=False
		)
		if self.m.check_in.allow_discard:
			how = self.m.gt("Press **Ready** to **check in**, or **Not ready** to **abort**!")
		else:
			how = self.m.gt("Press **Ready** to **check in**!")
		embed.add_field(name="\u2014", value=how + "\n\u200b", inline=False)
		embed.set_footer(**self._make_footer())
		return embed

	def snitch_flip(self, first_team: int = 0) -> Embed:
		"""🟡 The golden-snitch coin toss — announces which captain won the
		opening pick (decided by Match.new's captain shuffle). Flavour line
		chosen at random from constants.SNITCH_FLIP_LINES."""
		team = self.m.teams[first_team]
		captain = team[0] if len(team) else None
		line = random.choice(SNITCH_FLIP_LINES).format(
			captain=(captain.mention if captain else team.name),
			team=team.name,
		)
		return Embed(
			colour=Colour(0xf1c40f),
			title="🟡 The Snitch is released...",
			description=line,
		)

	def draft(self) -> Embed:
		"""Build the draft stage embed: team rosters, the unpicked pool, and whose
		turn it is to pick."""
		embed = Embed(
			colour=Colour(MATCH_COLOUR_DRAFT),
			title=self.m.gt("__**{queue}** is now on the draft stage!__").format(
				queue=self.m.queue.name[0].upper()+self.m.queue.name[1:]
			)
		)

		teams_names = [
			_house_team_label(
				t,
				avg_rating=sum(self.m.ratings[p.id] for p in t) // (len(t) or 1) if t else 0,
				ranked=self.m.ranked
			)
			for t in self.m.teams[:2]
		]
		team_players = [
			" \u200b ".join([
				self._ranked_nick(p) for p in t
			]) if len(t) else self.m.gt("empty")
			for t in self.m.teams[:2]
		]
		embed.add_field(name=teams_names[0], value=" \u200b ❲ \u200b " + team_players[0] + " \u200b ❳", inline=False)
		embed.add_field(name=teams_names[1], value=" \u200b ❲ \u200b " + team_players[1] + " \u200b ❳\n\u200b", inline=False)

		if len(self.m.teams[2]):
			embed.add_field(
				name=self.m.gt("Unpicked:"),
				value="\n".join((
					" \u200b " + self._ranked_nick(p)
				) for p in self.m.teams[2]),
				inline=False
			)

			if len(self.m.teams[0]) and len(self.m.teams[1]):
				msg = self.m.gt("Captains pick from the menu below the board (or with `/pick`).")
				pick_step = len(self.m.teams[0]) + len(self.m.teams[1]) - 2
				picker_team = self.m.teams[self.m.draft.pick_order[pick_step]] if pick_step < len(self.m.draft.pick_order)-1 else None
				if picker_team:
					msg += "\n" + self.m.gt("{member}'s turn to pick!").format(member=f"<@{picker_team[0].id}>")
			else:
				# Captains are always auto-assigned now (/capfor is gone); this
				# branch only renders if a roster somehow has an empty captain seat.
				msg = self.m.gt("Waiting for captains to be assigned…")

			embed.add_field(name="—", value=msg + "\n\u200b", inline=False)

		embed.set_footer(**self._make_footer())
		return embed

	def head_to_head(self) -> str | None:
		"""A 1v1's all-time record, "@a **5 – 3** @b" (Match._load_head_to_head)."""
		record = getattr(self.m, 'head_to_head', None)
		if record is None:
			return None
		if not any(record):
			return self.m.gt("Their first 1v1 against each other!")
		(p1,), (p2,), (wins1, wins2) = self.m.teams[0], self.m.teams[1], record
		return f"{p1.mention} **{wins1} – {wins2}** {p2.mention}"

	def final_message(self) -> Embed:
		"""Build the match-start embed: 1v1, team-vs-team, or plain player-list
		layout, plus server, start message, and streamers."""
		# ── Title: ALL CAPS queue name (Q6Bot style) ───────────────────────────
		embed = Embed(
			colour=Colour(MATCH_COLOUR_LIVE),
			title=(
				f"{self.m.queue.name.upper()} · CASUAL {self.m.cfg['team_size']}v{self.m.cfg['team_size']} has started!"
				if self.m.casual else f"{self.m.queue.name.upper()} has started!"
			)
		)

		if len(self.m.teams[0]) == 1 and len(self.m.teams[1]) == 1:
			# ── 1v1 ────────────────────────────────────────────────────────────
			p1, p2 = self.m.teams[0][0], self.m.teams[1][0]
			embed.add_field(
				name=self.m.gt("Players"),
				value=self._player_line(p1) + "\n" + self._player_line(p2),
				inline=False
			)
			if record := self.head_to_head():
				embed.add_field(name=self.m.gt("All-time record"), value=record, inline=False)

		elif len(self.m.teams[0]):
			# ── Team vs Team ───────────────────────────────────────────────────
			teams_names = [
				_house_team_label(
					t,
					avg_rating=sum(self.m.ratings[p.id] for p in t) // (len(t) or 1) if t else 0,
					ranked=self.m.ranked
				)
				for t in self.m.teams[:2]
			]
			team_players = [
				"\n".join(self._player_line(p) for p in t)
				for t in self.m.teams[:2]
			]
			team_players[1] += "\n\u200b"

			embed.add_field(name=teams_names[0], value=team_players[0], inline=False)
			embed.add_field(name=teams_names[1], value=team_players[1], inline=False)

			if self.m.ranked or self.m.cfg['pick_captains']:
				embed.add_field(
					name=self.m.gt("Captains"),
					value=" \u200b " + join_and([self.m.teams[0][0].mention, self.m.teams[1][0].mention]),
					inline=False
				)

		else:
			# ── Players list (no teams) ────────────────────────────────────────
			embed.add_field(
				name=self.m.gt("Players"),
				value="\n".join(self._player_line(p) for p in self.m.players),
				inline=False
			)
			if len(self.m.captains) and len(self.m.players) > 2:
				embed.add_field(
					name=self.m.gt("Captains"),
					value=" \u200b " + join_and([m.mention for m in self.m.captains]),
					inline=False
				)

		# ── Server ──────────────────────────────────────────────────────
		if self.m.cfg['server']:
			embed.add_field(
				name=self.m.qc.gt("Server"),
				value=f"`{self.m.cfg['server']}`",
				inline=True
			)

		# ── start_msg (set via /queue set start_msg) ───────────────────────────
		if self.m.cfg['start_msg']:
			embed.add_field(name="—", value=self.m.cfg['start_msg'] + "\n\u200b", inline=False)

		# ── Streamers ──────────────────────────────────────────────────────────
		if self.m.cfg['show_streamers'] and len(streamers := [p for p in self.m.players if isinstance(p.activity, Streaming)]):
			embed.add_field(
				name=self.m.qc.gt("Player streams"),
				inline=False,
				value="\n".join([f"{p.mention}: {p.activity.url}" for p in streamers]) + "\n\u200b"
			)

		embed.set_footer(**self._make_footer())
		return embed
