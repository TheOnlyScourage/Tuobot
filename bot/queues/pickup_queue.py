# -*- coding: utf-8 -*-

import traceback

from core.console import log
from core.cfg_factory import FactoryTable, CfgFactory, Variables, VariableTable
from core.utils import get_nick, get, SafeTemplateDict, spawn
from core.client import dc

import bot
from bot.queues.roster_rules import distinct, distinct_across


class PickupQueue:

	cfg_factory = CfgFactory(
		table=FactoryTable(name="pq_configs", p_key="pq_id", f_key="channel_id"),
		name="pq_config",
		sections=["General", "Teams", "Appearance"],
		icon='pq.png',
		# Nov 2026: removed description (no /help), promotion_role and
		# promotion_msg (only read by the never-reachable promote command). Saved
		# values for them are simply ignored.
		variables=[
			Variables.StrVar(
				"name",
				display="Queue name",
				section="General",
				notnull=True,
				verify=lambda name: len(name) and not any((c in name for c in ": \t\n")),
				verify_message="Invalid queue name. A queue name should be one word without +-: characters."
			),
			Variables.IntVar(
				"size",
				display="Queue size",
				section="General",
				verify=lambda i: 0 < i < 1001,
				notnull=True
			),
			Variables.BoolVar(
				"is_default",
				display="is default",
				section="General",
				default=1,
				description="Set if users can add to this queue without specifying its name.",
				notnull=True
			),
			Variables.BoolVar(
				"ranked",
				display="is ranked",
				section="General",
				default=0,
				description="Enable rating features on this queue.",
				notnull=True
			),
			Variables.IntVar(
				"priority",
				display="Queue priority",
				section="General",
				default=0,
				verify=lambda n: 0 <= n <= 1000,
				verify_message="Priority must be between 0 and 1000.",
				description="\n".join([
					"Higher-priority queues protect their members when a lower-priority queue starts.",
					"Example: ranked=100, bonanza=80 → players stay in ranked when bonanza pops.",
					"Set to 0 (default) to use the original behaviour (removed from all queues)."
				])
			),
			Variables.BoolVar(
				"autostart",
				display="Start when full",
				section="General",
				default=1,
				notnull=True
			),
			Variables.DurationVar(
				"check_in_timeout",
				display="Require check-in",
				section="General",
				verify=lambda i: 0 < i < 3601,
				default=60*5,
				verify_message="Check in timeout must be less than a hour.",
				description="Set the check-in stage duration."
			),
			Variables.BoolVar(
				"check_in_discard",
				display="Allow discard check-in",
				section="General",
				default=1,
				description="".join((
					"Allow to discard participation during the check-in stage ",
					"and abort the match if not everyone is ready in time.")),
				notnull=True
			),
			Variables.BoolVar(
				"check_in_discard_immediately",
				display="Check-in discard immediately",
				section="General",
				default=1,
				description="Revert check-in state immediately when someone discards check-in",
				notnull=True
			),
			Variables.IntVar(
				"team_size",
				display="Force team size",
				section="Teams",
				description="Force a maximum amount of players per team.",
				verify=lambda i: 0 < i < 101
			),
			Variables.OptionVar(
				"pick_teams",
				display="Pick teams",
				section="Teams",
				options=["draft", "matchmaking", "captain based matchmaking", "random teams", "no teams"],
				default="draft",
				description="\n".join([
					"Set how teams should be picked:",
					"  draft - host a draft stage where captains will have to pick players",
					"  matchmaking - form teams automatically based on players ratings",
					"  captain based matchmaking - top 2 rated players become captains",
					"  random teams - form teams randomly",
					"  no teams - do not form teams, only print the players list"
				]),
				notnull=True
			),
			Variables.OptionVar(
				"pick_captains",
				display="Pick captains",
				section="Teams",
				options=["smart", "by rating", "fair pairs", "random", "no captains"],
				default="smart",
				description="\n".join([
					"Set how captains should be picked. Every mode first drops players holding",
					"the bar role or with fewer than 25 games (most experienced fill in if <2 qualify):",
					"  smart - score all pairs by MMR similarity, Quidditch role, recent-captain penalty",
					"  by rating - the two highest-rated eligible players",
					"  fair pairs - random pair with closest ratings",
					"  random - pick captains randomly",
					"  no captains - do not pick captains automatically (draft queues fall back to smart)"
				]),
				notnull=True
			),
			Variables.StrVar(
				"pick_order",
				display="Teams picking order",
				section="Teams",
				verify=lambda s: set(s) == set("ab"),
				default="abababba",
				verify_message="Pick order can only contain a and b characters.",
				description="a - 1st team picks, b - 2nd team picks, example: ababba"
			),
			Variables.StrVar(
				"team_names",
				display="Team names",
				section="Teams",
				verify=lambda s: len(s.split()) == 2,
				verify_message="Team names must be exactly two words separated by space.",
				description="Team names separated by space, example: Alpha Beta"
			),
			Variables.StrVar(
				"team_emojis",
				display="Team emojis",
				section="Teams",
				verify=lambda s: len(s.split()) == 2,
				verify_message="Team emojis must be exactly two emojis separated by space.",
				description="Team emojis separated by space."
			),
			Variables.TextVar(
				"start_msg",
				display="Start message",
				section="Appearance",
				verify=lambda s: len(s) < 1001,
				description="Set additional information to be printed on a match start.",
				verify_message="Start message is too long."
			),
			Variables.TextVar(
				"start_direct_msg",
				display="Start direct message",
				section="Appearance",
				verify=lambda s: len(s) < 1001,
				description="\n".join([
					"Set the content of a direct message sent to players when the queue starts.",
					"You can use this aliases in text: {queue}, {channel}, {server}.",
					"If not set, default translated message is used."
				]),
				verify_message="Start direct message is too long."
			),
			Variables.TextVar(
				"server",
				display="Server",
				section="Appearance",
				description="Print this server on a match start.",
				verify=lambda s: len(s) < 501,
				verify_message="Server string is too long."
			),
			Variables.BoolVar(
				"show_streamers",
				display="Show streamers",
				section="Appearance",
				default=1,
				notnull=True,
				description="Show streaming players on a match start."
			),
			Variables.RoleVar(
				"blacklist_role",
				display="Blacklist role",
				section="General",
				description="Users with this role wont be able to add to this queue."
			),
			Variables.RoleVar(
				"whitelist_role",
				display="Whitelist role",
				section="General",
				description="Only users with this role will be able to add to this queue."
			),
			Variables.DurationVar(
				"match_lifetime",
				display="Match lifetime",
				verify=lambda i: 299 < i < 86401,
				verify_message="Must be not lesser than 5 minutes and not bigger than 24 hours.",
				section="General",
				description="Set a custom match life time before it times out. Default: 3 hours."
			),
			VariableTable(
				"aliases", display="Aliases", section="General",
				description="Other names for this queue.",
				variables=[
					Variables.StrVar("alias", notnull=True)
				]
			),
		]
	)

	@staticmethod
	def validate_name(name):
		if not len(name) or any((c in name for c in ": \t\n")):
			raise ValueError(f"Invalid queue name '{name}'. A queue name should be one word without +-: characters.")
		return name

	@classmethod
	async def create(cls, ctx, name, size=2):
		cfg = await cls.cfg_factory.spawn(ctx.channel.guild, f_key=ctx.channel.id)
		await cfg.update({"name": name, "size": str(size)})
		return cls(ctx.qc, cfg)

	def serialize(self):
		return dict(
			queue_type=self.__class__.__name__,
			queue_id=self.id,
			channel_id=self.qc.id,
			players=[i.id for i in self.queue if i],
			# Not saved until Dec 2026: a redeploy during a check-in forgot
			# everyone waiting on standby.
			standby=[i.id for i in self.standby if i]
		)

	@classmethod
	async def from_json(cls, data):
		"""Restore queue state from saved JSON.  Missing members are skipped
		gracefully instead of aborting the whole restore."""
		if (qc := bot.queue_channels.get(data['channel_id'])) is None:
			raise bot.Exc.ValueError("QueueChannel not found.")
		if (q := get(qc.queues, id=data['queue_id'])) is None:
			raise bot.Exc.ValueError("Queue not found.")
		if (guild := dc.get_guild(qc.guild_id)) is None:
			raise bot.Exc.ValueError("Guild not found.")

		# Skip members who left the server instead of failing the whole restore
		def present(user_ids):
			return [p for p in (guild.get_member(uid) for uid in user_ids or []) if p is not None]

		q.queue = present(data['players'])
		q.standby = present(data.get('standby'))  # missing in snapshots from before Dec 2026
		if q.length and q not in bot.active_queues:
			bot.active_queues.append(q)

	def __init__(self, qc, cfg):
		self.qc = qc
		self.cfg = cfg
		self.id = self.cfg.p_key
		self.queue = []
		self.standby = []  # players who add while a match is in check-in or draft
		# Ids of the players this queue is creating a match for at this moment:
		# already out of the queue, not in bot.active_matches yet.
		self.starting = set()

	@property
	def name(self):
		return self.cfg.name

	@property
	def status(self):
		return f"{len(self.queue)}/{self.cfg.size}"

	@property
	def who(self):
		return "/".join([f"`{get_nick(m)}`" for m in self.queue])

	@property
	def length(self):
		return len(self.queue)

	def _match_cfg(self):
		return dict(
			team_names=self.cfg.team_names.split(" ") if self.cfg.team_names else None,
			team_emojis=self.cfg.team_emojis.split(" ") if self.cfg.team_emojis else None,
			ranked=self.cfg.ranked, pick_captains=self.cfg.pick_captains,
			pick_teams=self.cfg.pick_teams, pick_order=self.cfg.pick_order,
			check_in_timeout=self.cfg.check_in_timeout,
			check_in_discard=self.cfg.check_in_discard, check_in_discard_immediately=self.cfg.check_in_discard_immediately,
			match_lifetime=self.cfg.match_lifetime,
			start_msg=self.cfg.start_msg, server=self.cfg.server,
			# Was never passed on, so the queue's "Show streamers" switch did nothing.
			show_streamers=self.cfg.show_streamers
		)

	async def reset(self):
		self.queue = []
		self.standby = []  # or they'd be queued again when the check-in ends
		if self in bot.active_queues:
			bot.active_queues.remove(self)

	async def check_allowed_to_add(self, member):
		if (
			self.cfg.blacklist_role and self.cfg.blacklist_role in member.roles
			or self.cfg.whitelist_role and self.cfg.whitelist_role not in member.roles
		):
			raise bot.Exc.PermissionError(
				self.qc.gt("You are not allowed to add to {queues} queues.".format(queues=self.name))
			)

	async def add_member(self, ctx, member):
		if (
			self.cfg.blacklist_role and self.cfg.blacklist_role in member.roles
			or self.cfg.whitelist_role and self.cfg.whitelist_role not in member.roles
		):
			return bot.Qr.NotAllowed

		# ── Standby pool ─────────────────────────────────────────────────────
		# Standby only applies during the CHECK_IN phase — that's the only
		# stage where late joiners can still claim a slot. Once a match reaches
		# DRAFT or WAITING_REPORT, new adders go straight into the normal queue
		# so they're ready for the next match.
		active_match = next(
			(
				m for m in bot.active_matches
				if m.queue.id == self.id and m.state == m.CHECK_IN
			),
			None
		)
		log.info(
			f"[add_member] queue={self.name} member={member.display_name} "
			f"active_match_in_checkin={active_match.id if active_match else None} "
			f"standby_before={[m.display_name for m in self.standby]}"
		)
		if active_match is not None:
			if member in self.queue or member in self.standby or member in active_match.players:
				log.info(f"[add_member] {member.display_name} already present, returning Duplicate")
				return bot.Qr.Duplicate
			self.standby.append(member)
			log.info(f"[add_member] {member.display_name} added to standby (now {len(self.standby)} players)")
			return bot.Qr.Success

		# If there's no check-in but standby has stale entries (e.g. from a
		# previous match that already finished), flush them back into the queue
		# proper so they can join the next match normally.
		if self.standby:
			log.info(f"[add_member] moving {len(self.standby)} stale standby players back into the queue")
			self.release_standby()

		if len(self.queue) >= self.cfg.size:
			return bot.Qr.QueueFull

		if member not in self.queue:
			self.queue.append(member)
			if self not in bot.active_queues:
				bot.active_queues.append(self)
			if len(self.queue) == self.cfg.size and self.cfg.autostart:
				await self.start(ctx)
				return bot.Qr.QueueStarted
			return bot.Qr.Success
		else:
			return bot.Qr.Duplicate

	def is_added(self, member):
		return member in self.queue or member in self.standby

	def pop_members(self, *members):
		ids = [m.id for m in members]
		in_queue = [member for member in self.queue if member.id in ids]
		in_standby = [member for member in self.standby if member.id in ids]
		for m in in_queue:
			self.queue.remove(m)
		for m in in_standby:
			self.standby.remove(m)
		return in_queue + in_standby

	def release_standby(self):
		"""No check-in left to stand by for: everyone on standby is simply queued,
		in the order they came. Nobody is dropped. (Only as many as the queue's
		size used to fit, so the third person waiting on a 1v1's check-in lost
		their spot without a word.)"""
		self.queue = distinct(self.queue + self.standby)
		self.standby = []
		if self.queue and self not in bot.active_queues:
			bot.active_queues.append(self)

	async def start_next(self):
		"""A check-in just finished and its standby players are queued again. If
		they fill the queue by themselves, start their match. Nothing used to:
		two people who pressed Join while a 1v1 was checking in sat in a full
		queue (2/2) that never started and that nobody else could join (Dec 2026).

		Never raises: a problem here must not reach the match that just started."""
		lineup = self.queue[:self.cfg.size]
		if not self.cfg.autostart or len(lineup) < self.cfg.size:
			return
		# One check-in at a time: when the one that's running (or about to) is
		# over, this runs again.
		if any(m.queue is self and m.state in (m.INIT, m.CHECK_IN) for m in bot.active_matches):
			return
		if any(p.id in self.starting for p in lineup):
			return
		try:
			await self.start(bot.SystemContext(self.qc), players=lineup)
		except (Exception, bot.Exc.PubobotException) as e:
			log.error(f"[start_next] {self.name}: {e}\n{traceback.format_exc()}")

	async def start(self, ctx, players=None, team_size=None, casual=False):
		"""Start a match from this queue. By default: everyone queued, at the
		configured team size.

		/recommend passes an explicit subset with a smaller `team_size` and
		casual=True. Casual games are filler while the real queue keeps
		filling: the players STAY queued (nothing removed, offline immunity
		kept), teams are assigned instantly at random (no check-in, no
		draft), and with ranked=False the match posts its start embed and
		finishes on the spot — no report, no MMR, no records. The real queue
		can pop underneath them at any moment."""
		if players is None:
			players = list(self.queue)
		# One slot per person. A doubled entry started a 1v1 against
		# themselves whose result then couldn't be saved (Nov 11 + Nov 20).
		# Never start from a damaged list: fix the list and stop.
		if len(distinct(players)) != len(players):
			self.queue = distinct(self.queue)
			log.error(f"[start] {self.name}: someone was listed twice {[p.display_name for p in players]}; not started")
			raise bot.Exc.PubobotException(self.qc.gt(
				"Someone was listed twice in **{queue}**, so it didn't start. The list is fixed now."
			).format(queue=self.name))
		if len(players) < 2:
			raise bot.Exc.PubobotException(self.qc.gt("Not enough players to start the queue."))

		if team_size is None:
			if self.cfg.team_size:
				team_size = min(int(self.cfg.size / 2), int(self.cfg.team_size))
			else:
				team_size = int(self.cfg.size / 2)

		if casual:
			match_cfg = self._match_cfg()
			match_cfg.update(
				ranked=False, casual=True, check_in_timeout=0,
				pick_captains="no captains", pick_teams="random teams",
				team_names=["Team A", "Team B"], team_emojis=None,
			)
			fmt = f"{team_size}v{team_size}"
			spawn(self.qc._dm_members(
				players,
				self.qc.gt("**{queue}** casual {fmt} has started @ {channel}!").format(
					queue=self.name, fmt=fmt, channel=ctx.channel.mention
				)
			), name="casual start DMs")
			await bot.Match.new(ctx, self, players, team_size=team_size, **match_cfg)
			return

		player_ids = {p.id for p in players}
		if player_ids & self.starting:
			raise bot.Exc.PubobotException(self.qc.gt("**{queue}** is already starting.").format(queue=self.name))

		# ── Save states that survive match start ──────────────────────────────
		# allow_offline / auto_ready are cleared by remove_players() inside
		# queue_started(); we restore them after Match.new() so they persist
		# through check-in (and a failed one). Check-in completing ends both.
		saved_offline    = {uid for uid in bot.allow_offline if uid in player_ids}
		saved_auto_ready = {uid: t for uid, t in bot.auto_ready.items() if uid in player_ids}

		# ── Queue-priority protection ─────────────────────────────────────────
		# A player who is also in a queue with STRICTLY HIGHER priority than this
		# one is protected: they must NOT be removed from any queue when this
		# queue starts, and must not trigger the "removed from all queues"
		# message. Priority protection is permanent — they stay queued in the
		# higher-priority queue through and beyond this match.
		# We collect those user-IDs and pass them as `exclude` so the removal
		# chain (queue_started → remove_players → remove_members) skips them
		# entirely. This replaces the old remove-everyone-then-readd approach,
		# which briefly removed them and fired the misleading message.
		my_priority = getattr(self.cfg, 'priority', None) or 0
		protected_ids = set()
		for qc in bot.queue_channels.values():
			for q in qc.queues:
				if q is self:
					continue
				q_priority = getattr(q.cfg, 'priority', None) or 0
				if q_priority > my_priority:
					for p in players:
						if q.is_added(p):
							protected_ids.add(p.id)

		dm_text = self.cfg.start_direct_msg or self.qc.gt("**{queue}** pickup has started @ {channel}!")
		created = False
		# Creating the match takes a moment, and until it exists its players are
		# in neither the queue nor a match. Tapping Join again right then put them
		# back in line, and the next pop gave them a second match (Dec 2026):
		# check_allowed_to_add turns away whoever is listed here.
		self.starting.update(player_ids)
		try:
			# A normal start makes any open /recommend proposal moot.
			from bot.queues.recommend import cancel_for
			await cancel_for(self, self.qc.gt("the queue filled up"))

			await self.qc.queue_started(
				ctx,
				members=players,
				message=dm_text.format_map(SafeTemplateDict(
					queue=self.name,
					channel=ctx.channel.mention,
					server=self.cfg.server
				)),
				exclude=protected_ids
			)
			# `exclude` keeps protected players queued EVERYWHERE. They belong only
			# in the higher-priority queues that protect them, so drop them now from
			# every other queue, this one included, like everyone else. Left in this
			# queue, its next pop put them in a second match (Nov 2026 audit). Left
			# in another low-priority queue (a 2v2), that queue filling during this
			# check-in did the same (Nov 26).
			if protected_ids:
				self._drop_protected(players, protected_ids, my_priority)

			await bot.Match.new(ctx, self, players, team_size=team_size, **self._match_cfg())
			created = True
		except (Exception, bot.Exc.PubobotException) as e:
			# Everyone was already taken out of the queues above. If the match
			# can't be created (a database blip, say) they used to vanish from the
			# queue with no match either: put them back in this queue, unstarted.
			for p in players:
				if p not in self.queue:
					self.queue.append(p)
			if self not in bot.active_queues:
				bot.active_queues.append(self)
			log.error(
				f"[start] {self.name}: the match couldn't be created; the players were put back in the queue.\n"
				+ traceback.format_exc()
			)
			raise bot.Exc.PubobotException(self.qc.gt(
				"The **{queue}** match couldn't be started, so everyone is back in the queue. "
				"A moderator can try again with `/queue start {queue}`."
			).format(queue=self.name)) from e
		finally:
			self.starting.difference_update(player_ids)
			# ── Restore states after match creation (or a failed one) ──────────
			# Offline immunity lasts until the next match: it rides through
			# check-in (a failed one puts everyone back in the queue) and ends
			# when check-in completes (CheckIn._finish). With no check-in the
			# match is under way already, so it isn't handed back.
			if not created or self.cfg.check_in_timeout:
				for uid in saved_offline:
					if uid not in bot.allow_offline:
						bot.allow_offline.append(uid)
			bot.auto_ready.update(saved_auto_ready)

		# A player waiting in a lower-priority match's check-in (a 1v1 while
		# this 6v6 filled) is in this match now. Let that check-in go without
		# them. It used to wait them out and then give them a missed check-in
		# strike for joining the bigger game, or keep them in both matches.
		await self._release_from_lower_check_ins(players, my_priority)

	def _drop_protected(self, players, protected_ids, my_priority):
		"""Take priority-protected players out of every queue that isn't
		higher-priority than this one (this queue included). The higher ones
		keep them; that is all the protection is for."""
		protected = [p for p in players if p.id in protected_ids]
		channels = list(bot.queue_channels.values())
		if self.qc not in channels:
			channels.append(self.qc)
		for qc in channels:
			dropped = {}
			for q in qc.queues:
				if (getattr(q.cfg, 'priority', None) or 0) > my_priority:
					continue
				for m in q.pop_members(*protected):
					dropped[m.id] = m
				if not q.length and q in bot.active_queues:
					bot.active_queues.remove(q)
			for m in dropped.values():
				if not any(q.is_added(m) for q in qc.queues):
					bot.expire.cancel(qc, m)

	async def _release_from_lower_check_ins(self, players, my_priority):
		"""See start(): free this match's players from lower-priority check-ins."""
		ids = {p.id for p in players}
		for m in list(bot.active_matches):
			if m.queue is self or m.state != m.CHECK_IN:
				continue
			if (getattr(m.queue.cfg, 'priority', None) or 0) >= my_priority:
				continue
			leaving = [p for p in m.players if p.id in ids]
			if not leaving:
				continue
			try:
				await m.check_in.release(bot.SystemContext(m.qc), leaving, self.name)
			except (Exception, bot.Exc.PubobotException):
				log.error(
					f"[start] {self.name}: couldn't release {[p.display_name for p in leaving]} "
					f"from match {m.id}'s check-in\n" + traceback.format_exc()
				)

	async def fake_ranked_match(self, ctx, winners, losers, aborted=False):
		"""Admin /match create: inject a ranked result without a live match.
		`aborted` (not the pre-July-2026 `draw`) must be threaded through all
		three hops — commands/matches.py → here → Match.fake_ranked_match — or
		the command dies with a TypeError before touching anything."""
		if not self.cfg.ranked:
			raise bot.Exc.ValueError("Specified queue is not ranked.")
		await bot.Match.fake_ranked_match(
			ctx, self, self.qc, winners, losers, aborted=aborted,
			team_names=self.cfg.team_names.split(" ") if self.cfg.team_names else None,
		)

	async def revert(self, ctx, not_ready, ready):
		old_players = list(self.queue)

		# Standby players (who added during check-in/draft) fill slots first
		standby_players = list(self.standby)
		self.standby = []

		# One slot per person, and whoever wasn't ready stays out. A ready
		# player who was still listed here went back in TWICE: the 1v1
		# re-popped and started them against themselves (Worpel Nov 11,
		# GreenBlackKatt Nov 20; the stale listing was fixed Nov 25).
		ready, standby_players, old_players = distinct_across(not_ready, ready, standby_players, old_players)

		self.queue = list(ready)
		if self.cfg.autostart:
			# 1) Pull from standby first (the whole point of this feature)
			while len(self.queue) < self.cfg.size and len(standby_players):
				self.queue.append(standby_players.pop(0))
			# 2) Then fall back to anyone else who was already in queue
			while len(self.queue) < self.cfg.size and len(old_players):
				self.queue.append(old_players.pop(0))

			if len(self.queue) >= self.cfg.size:
				# Start exactly this lineup; everyone left over simply stays
				# queued. They used to be put back AFTER start(), by replacing
				# the list, so someone who pressed Join while the match was being
				# created was told they were in and then dropped (Dec 2026).
				lineup = list(self.queue)
				self.queue = lineup + old_players + standby_players
				await self.start(ctx, players=lineup)
			else:
				# Didn't fill — leftover standby + old_players stay queued
				self.queue.extend(standby_players)
				for p in ready:
					await self.qc.update_expire(p)
		else:
			self.queue = list(ready) + standby_players + old_players
			for p in ready:
				await self.qc.update_expire(p)

		await ctx.notice(self.qc.topic)
		if self not in bot.active_queues and self.length:
			bot.active_queues.append(self)
