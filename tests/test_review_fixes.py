# -*- coding: utf-8 -*-
"""The bugs found when the whole bot was reviewed on Dec 21, 2026 (8 to 12
while testing the fixes for the others, most of them by a random stress run):

1. /swap with someone outside the match goes through Draft.sub_for, like
   /match sub_player. A swapped-out player who had pressed Ready used to play
   anyway, and the new player stayed queued on the other channel.
2. Going offline, or leaving the server, also takes a player off standby.
3. The 41 alert fires for drafts that finish between :33 and :41, not for every
   match already being played at :33.
4. Playing a 1v1 doesn't cost anyone the Allow offline that holds their 6v6 spot.
5. A rating of 0 is a rating, not a missing one (which counts as 1500).
6. A redeploy during a check-in remembers who is on standby.
7. Someone who presses Join while a failed check-in re-pops stays queued.
8. After a captain is subbed out mid-series, their team can still post codes.
9. People on standby who fill the queue by themselves get their match.
10. /rating penalty works right after a season reset, when ratings are blank.
11. The saved state fits in the database when several matches are running.
12. Tapping Join again while your match is being created doesn't queue you, and
    nobody is called to a 1v1 check-in when the 6v6 has them.
13. The last Ready landing while standby is being pulled in doesn't leave extra
    players in the match.

The real functions are pulled out of the source with ast and run against small
fakes, like the other guard files, so the suite needs nothing but pytest."""
import __future__
import ast
import asyncio
import importlib.util
import sys
import time
import traceback
import types
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _src(rel):
	return (ROOT / rel).read_text(encoding="utf-8")


def _find(rel, name, cls=None):
	scope = ast.parse(_src(rel))
	if cls:
		scope = next(n for n in scope.body if isinstance(n, ast.ClassDef) and n.name == cls)
	return next(n for n in scope.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def _extract(rel, names, ns, cls=None):
	"""Compile just these functions into `ns` (decorators dropped, so a
	classmethod is called with its cls as the first argument)."""
	picked = [_find(rel, name, cls) for name in names]
	for fn in picked:
		fn.decorator_list = []
	code = compile(
		ast.Module(body=picked, type_ignores=[]), str(ROOT / rel), "exec",
		flags=__future__.annotations.compiler_flag, dont_inherit=True,
	)
	exec(code, ns)
	return ns


def _load(name, rel):
	spec = importlib.util.spec_from_file_location(name, ROOT / rel)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


roster_rules = _load("tuobot_roster_rules_review", "bot/queues/roster_rules.py")


class _BotError(BaseException):
	pass


EXC = types.SimpleNamespace(**{
	n: type(n, (_BotError,), {}) for n in
	("InMatchError", "MatchStateError", "NotFoundError", "ValueError", "PubobotException")
})


class _P:
	def __init__(self, uid):
		self.id = uid
		self.name = self.display_name = f"p{uid}"
		self.mention = f"<@{uid}>"

	def __repr__(self):
		return self.name


p1, p2, p3, p4, p5, p6, p7 = (_P(i) for i in range(1, 8))


def _same(text):
	return text


def _run(coro):
	return asyncio.run(coro)


# ── 1. /swap ─────────────────────────────────────────────────────────────────

CHECK_IN, DRAFT, WAITING_REPORT = 1, 2, 3


def _swap_setup(state):
	qc = types.SimpleNamespace(gt=_same, queues=[])
	subs, notices, said = [], [], []
	match = types.SimpleNamespace(
		CHECK_IN=CHECK_IN, DRAFT=DRAFT, WAITING_REPORT=WAITING_REPORT, state=state,
		qc=qc, queue=types.SimpleNamespace(name="6v6"), players=[p1, p2], teams=[[p1], [p2], []], fill_subs={},
	)

	async def sub_for(ctx, out, into, force=False):
		subs.append((out, into, force))

	async def notice(text):
		notices.append(text)

	async def success(text):
		said.append(text)

	match.draft = types.SimpleNamespace(sub_for=sub_for)
	ctx = types.SimpleNamespace(
		qc=qc, notice=notice, success=success, check_perms=lambda p: None, Perms=types.SimpleNamespace(MODERATOR=2),
	)
	ns = _extract("bot/commands/matches.py", ["_call_to_check_in", "sub_force", "swap_players"], {
		"bot": types.SimpleNamespace(active_matches=[match], Exc=EXC),
		"find": lambda pred, seq: next((x for x in seq if pred(x)), None),
		"get_nick": lambda p: p.name,
	})
	return ns, ctx, match, subs, notices, said


@pytest.mark.parametrize("state", [CHECK_IN, DRAFT, WAITING_REPORT])
@pytest.mark.parametrize("order", [(p1, p5), (p5, p1)])
def test_swapping_an_outsider_in_takes_the_same_path_as_sub_player(state, order):
	ns, ctx, match, subs, notices, said = _swap_setup(state)
	_run(ns["swap_players"](ctx, *order))
	# Draft.sub_for puts p5 in p1's exact slot, clears p1's Ready, takes p5 out
	# of every queue on every channel and redraws the board.
	assert subs == [(p1, p5, True)]
	assert match.fill_subs == {}  # a plain swap never redirects a loss
	assert "**p1** ↔ **p5**" in said[-1]
	if state == CHECK_IN:
		assert len(notices) == 1 and "<@5>" in notices[0] and "Press **Ready**" in notices[0]
	else:
		assert notices == []


def test_sub_player_during_check_in_calls_the_new_player_and_answers_the_mod():
	ns, ctx, match, subs, notices, said = _swap_setup(CHECK_IN)
	_run(ns["sub_force"](ctx, p1, p5))
	assert subs == [(p1, p5, True)] and match.fill_subs == {5: (1, 0)}
	assert len(notices) == 1 and "<@5>" in notices[0]


def test_sub_for_leaves_every_queue_on_every_channel():
	src = ast.unparse(_find("bot/match/draft.py", "sub_for", cls="Draft"))
	assert "await bot.remove_players(player2" in src


# ── 2. standby and going offline ─────────────────────────────────────────────

def _queue(**kw):
	ns = _extract("bot/queues/pickup_queue.py", ["pop_members", "is_added"], {}, cls="PickupQueue")

	class Queue:
		pop_members = ns["pop_members"]
		is_added = ns["is_added"]
		length = property(lambda self: len(self.queue))

	q = Queue()
	q.queue, q.standby = list(kw.pop("queue", [])), list(kw.pop("standby", []))
	q.__dict__.update(kw)
	return q


def test_going_offline_takes_a_player_off_standby():
	posted, cancelled = [], []

	async def notice(text):
		posted.append(text)

	fake_bot = types.SimpleNamespace(
		SystemContext=lambda qc: types.SimpleNamespace(notice=notice),
		expire=types.SimpleNamespace(cancel=lambda qc, m: cancelled.append(m)),
	)
	ns = _extract("bot/queue_channel.py", ["remove_members"], {
		"bot": fake_bot, "get_nick": lambda p: p.name, "join_and": lambda names: " & ".join(names),
	}, cls="QueueChannel")
	q = _queue(queue=[], standby=[p5, p6])  # the queue popped: only standby is left
	qc = types.SimpleNamespace(queues=[q], topic="> no players", gt=_same)
	_run(ns["remove_members"](qc, p5, reason="offline"))
	assert q.standby == [p6] and cancelled == [p5]
	assert posted[-1] == "**p5** were removed from all queues (member offline)."
	posted.clear()
	_run(ns["remove_members"](qc, p7, reason="offline"))  # not waiting anywhere: silence
	assert posted == []


def test_joining_a_match_reaches_standby_on_channels_with_an_empty_queue():
	seen = []

	def channel(name):
		async def remove_members(*users, reason=None, exclude=None):
			seen.append((name, users, reason, exclude))
		return types.SimpleNamespace(remove_members=remove_members)

	fake_bot = types.SimpleNamespace(active_queues=[], queue_channels={1: channel("6v6"), 2: channel("1v1")})
	ns = _extract("bot/main.py", ["remove_players"], {"bot": fake_bot})
	_run(ns["remove_players"](p5, reason="pickup started", exclude={6}))
	assert seen == [("6v6", (p5,), "pickup started", {6}), ("1v1", (p5,), "pickup started", {6})]


# ── 3. the 41 alert ──────────────────────────────────────────────────────────

def _alerts():
	alerts, safe = [], []

	async def send_alert(m):
		alerts.append(m.id)

	async def send_safe(qc_id):
		safe.append(qc_id)

	fake_bot = types.SimpleNamespace(bot_ready=True, active_matches=[])
	ns = _extract("bot/alerts.py", ["think"], {
		"bot": fake_bot, "datetime": datetime, "_past_draft": None, "_channel_state": {},
		"_send_alert": send_alert, "_send_safe": send_safe,
	})

	def at(minute, hour=20):
		_run(ns["think"](datetime(2026, 12, 21, hour, minute).timestamp()))

	def match(mid, state):
		m = types.SimpleNamespace(id=mid, state=state, WAITING_REPORT=WAITING_REPORT, qc=types.SimpleNamespace(id=222))
		fake_bot.active_matches.append(m)
		return m

	return at, match, alerts, safe


def test_41_alert_only_for_drafts_finishing_in_the_window():
	at, match, alerts, safe = _alerts()
	early, in_window = match(1, DRAFT), match(2, DRAFT)
	at(5)
	early.state = WAITING_REPORT  # drafted at :20
	at(20)
	at(33)
	assert alerts == []           # being played at :33 is not "just drafted"
	in_window.state = WAITING_REPORT
	at(36)
	at(37)
	assert alerts == [2]          # once, for the draft that finished at :36
	at(42)
	at(42)
	assert safe == [222]
	at(33, hour=21)
	at(42, hour=21)
	assert alerts == [2] and safe == [222]  # still playing an hour later: nothing new


def test_41_alert_ignores_matches_restored_by_a_redeploy():
	at, match, alerts, safe = _alerts()
	match(1, WAITING_REPORT)
	redrafting = match(2, DRAFT)
	at(35)  # first look after the restart
	assert alerts == []
	redrafting.state = WAITING_REPORT
	at(36)
	assert alerts == [2]


# ── 4. Allow offline while playing a 1v1 ─────────────────────────────────────

def _finish_1v1(six_priority, queue=(), standby=(), steps=None, board_fails=False):
	"""p1 and p2 finish a 1v1 check-in with Allow offline on. Who still has it?"""
	steps = [] if steps is None else steps
	six = types.SimpleNamespace(cfg=types.SimpleNamespace(priority=six_priority), queue=list(queue), standby=list(standby))
	fake_bot = types.SimpleNamespace(
		auto_ready={}, allow_offline=[1, 2], queue_channels={6: types.SimpleNamespace(queues=[six])},
	)
	ns = _extract("bot/match/check_in.py", ["_finish"], {"bot": fake_bot, "DiscordException": Exception}, cls="CheckIn")

	async def next_state(ctx):
		steps.append("this match")
		if board_fails:
			raise RuntimeError("Discord is down")

	async def start_next():
		steps.append("next match")

	duel = types.SimpleNamespace(cfg=types.SimpleNamespace(priority=0), start_next=start_next)
	me = types.SimpleNamespace(message=None, m=types.SimpleNamespace(players=[p1, p2], queue=duel, next_state=next_state))
	_run(ns["_finish"](me, None))
	return fake_bot.allow_offline


def test_a_1v1_keeps_allow_offline_for_whoever_still_waits_for_the_6v6():
	assert _finish_1v1(100, queue=[p1]) == [1]
	assert _finish_1v1(100, standby=[p1]) == [1]
	assert _finish_1v1(0, queue=[p1]) == []  # same priority: that queue lets them go too
	assert _finish_1v1(100) == []


def test_nothing_else_ends_it_first():
	"""finalize_race_results cleared everyone's right before _finish could keep it."""
	assert "allow_offline" not in ast.unparse(_find("bot/match/standby.py", "finalize_race_results"))


def test_the_4am_sweep_spares_only_a_running_check_in():
	"""Someone mid-1v1 can still have it now, for a 6v6 queue the sweep empties."""
	def m(state, *players):
		return types.SimpleNamespace(state=state, INIT=0, CHECK_IN=CHECK_IN, players=list(players))

	fake_bot = types.SimpleNamespace(
		allow_offline=[1, 2, 3, 4], active_matches=[m(0, p1), m(CHECK_IN, p2), m(WAITING_REPORT, p3)],
	)
	ns = _extract("bot/queues/daily_clear.py", ["_reset_offline_immunity"], {
		"bot": fake_bot, "log": types.SimpleNamespace(info=lambda text: None),
	}, cls="DailyClear")
	ns["_reset_offline_immunity"]()
	assert fake_bot.allow_offline == [1, 2]


# ── 5. a rating of 0 ─────────────────────────────────────────────────────────

def test_a_rating_of_zero_counts_as_zero(mmr_engine):
	rows = {1: {"rating": 0}, 2: {"rating": 1000}, 3: {"rating": None}}
	assert mmr_engine.team_average(rows, [p1]) == 0
	assert mmr_engine.team_average(rows, [p1, p2]) == 500
	assert mmr_engine.team_average(rows, [p3]) == 1500  # no rating at all: the default
	changes = mmr_engine.compute_mmr_changes(ratings_by_id=rows, winners=[p2], losers=[p1])
	assert changes == {2: 20, 1: -20}  # the favourite won; it paid ±135 as an "upset"


def test_registration_keeps_zero_and_bottoms_out_at_one():
	src = _src("bot/stats/stats.py")
	assert "or 1500" not in ast.unparse(_find("bot/stats/stats.py", "register_match_ranked"))
	assert "\nRATING_FLOOR = 1\n" in src
	assert "max(0, cur_rating" not in src and src.count("max(RATING_FLOOR, ") == 2


# ── 6. standby across a redeploy ─────────────────────────────────────────────

def test_standby_is_saved_and_restored():
	server = {p.id: p for p in (p1, p5, p6)}
	q = types.SimpleNamespace(id=7, length=0, queue=[], standby=[])
	qc = types.SimpleNamespace(id=222, guild_id=111, queues=[q])
	ns = _extract("bot/queues/pickup_queue.py", ["serialize", "from_json"], {
		"bot": types.SimpleNamespace(queue_channels={222: qc}, active_queues=[], Exc=EXC),
		"dc": types.SimpleNamespace(get_guild=lambda gid: types.SimpleNamespace(get_member=server.get)),
		"get": lambda seq, id: next((x for x in seq if x.id == id), None),
	}, cls="PickupQueue")
	saved = ns["serialize"](types.SimpleNamespace(id=7, qc=qc, queue=[p1], standby=[p5, p7, p6]))
	assert saved["players"] == [1] and saved["standby"] == [5, 7, 6]
	_run(ns["from_json"](None, saved))
	assert q.queue == [p1] and q.standby == [p5, p6]  # p7 left the server meanwhile
	del saved["standby"]  # a snapshot from before this was saved
	_run(ns["from_json"](None, saved))
	assert q.queue == [p1] and q.standby == []


def test_a_queue_with_only_standby_is_saved():
	"""During a check-in the queue itself is empty, so `length > 0` skipped it."""
	src = ast.unparse(_find("bot/main.py", "save_state"))
	assert "if q.length or q.standby:" in src


# ── 7. Join during a re-pop ──────────────────────────────────────────────────

def _repop(start):
	posted = []

	async def notice(text):
		posted.append(text)

	fake_bot = types.SimpleNamespace(active_queues=[])
	ns = _extract("bot/queues/pickup_queue.py", ["revert"], {
		"bot": fake_bot, "distinct_across": roster_rules.distinct_across,
	}, cls="PickupQueue")
	q = _queue(
		queue=[], standby=[p5, p6], cfg=types.SimpleNamespace(size=4, autostart=1),
		qc=types.SimpleNamespace(topic="topic"),
	)
	q.start = types.MethodType(start, q)
	return q, lambda: _run(ns["revert"](q, types.SimpleNamespace(notice=notice), [p1], [p2, p3, p4]))


def test_a_join_while_the_queue_re_pops_is_kept():
	started = []

	async def start(self, ctx, players=None):
		started.append(list(players))
		self.pop_members(*players)       # what start() does first
		assert self.queue == [p6]        # the leftover waits in the queue, not in limbo
		self.queue.append(p7)            # p7 presses Join while the match is being created

	q, revert = _repop(start)
	revert()
	assert started == [[p2, p3, p4, p5]]  # the ready players plus the first on standby
	assert q.queue == [p6, p7] and q.standby == []


def test_a_failed_re_pop_loses_nobody():
	async def start(self, ctx, players=None):
		self.pop_members(*players)
		self.queue.extend(players)       # start() puts its lineup back when the match can't be created
		raise EXC.PubobotException("database went away")

	q, revert = _repop(start)
	with pytest.raises(_BotError):
		revert()
	assert sorted(p.id for p in q.queue) == [2, 3, 4, 5, 6]


# ── 8. game codes after a sub ────────────────────────────────────────────────

def _codes(**state):
	ns = _extract("bot/match/party_code.py", ["replace_player", "_team_of"], {}, cls="PartyCode")
	pc = types.SimpleNamespace(
		m=types.SimpleNamespace(teams=[[p1, p2], [p3, p4], []]),
		ready_order=[p1], second_captain=p3, pending_captain=p3, pending_team_ids={3, 4},
	)
	pc.__dict__.update(state)
	pc.replace_player = types.MethodType(ns["replace_player"], pc)
	pc.team_of = types.MethodType(ns["_team_of"], pc)
	return pc


def test_a_subbed_out_captain_hands_the_codes_to_the_new_one():
	pc = _codes()
	pc.m.teams[1][0] = p5  # Draft._swap_in seats p5 in p3's captain slot, then tells the prompts
	pc.replace_player(p3, p5)
	assert pc.pending_team_ids == {4, 5}                       # p5 may post, p3 may not
	assert pc.team_of(pc.second_captain) is pc.m.teams[1]      # the Game 3 prompt finds the team again
	assert pc.pending_captain is p5


def test_a_captain_who_already_said_ready_stays_ready_after_a_sub():
	pc = _codes(second_captain=None)
	pc.replace_player(p1, p6)
	assert pc.ready_order == [p6]  # not a "second captain" when p6 also reacts
	assert pc.pending_team_ids == {3, 4} and pc.pending_captain is p3


def test_every_sub_tells_the_code_prompts():
	src = ast.unparse(_find("bot/match/draft.py", "_swap_in", cls="Draft"))
	assert "self.m.party_code.replace_player(player1, player2)" in src


# ── 9. standby players who fill the queue ────────────────────────────────────

def _check_in_over(queue=(), standby=(), size=2, autostart=1, matches=(), starting=(), error=None):
	"""A queue just after a check-in, with the real release_standby and start_next."""
	started, logged = [], []
	fake_bot = types.SimpleNamespace(
		active_queues=[], active_matches=list(matches), Exc=EXC, SystemContext=lambda qc: "system",
	)
	ns = _extract("bot/queues/pickup_queue.py", ["release_standby", "start_next"], {
		"bot": fake_bot, "distinct": roster_rules.distinct, "traceback": traceback,
		"log": types.SimpleNamespace(error=logged.append),
	}, cls="PickupQueue")

	async def start(ctx, players=None):
		assert ctx == "system"  # its own context: never the button press that ended the last check-in
		if error:
			raise error
		started.append(players)

	q = _queue(queue=queue, standby=standby, name="1v1", qc=None, start=start, starting=set(starting),
		cfg=types.SimpleNamespace(size=size, autostart=autostart))
	q.release = lambda: ns["release_standby"](q)
	q.next = lambda: _run(ns["start_next"](q))
	return q, fake_bot, started, logged


def _m(queue, state):
	return types.SimpleNamespace(queue=queue, state=state, INIT=0, CHECK_IN=CHECK_IN)


def test_standby_goes_back_to_the_queue_in_order_and_nobody_is_dropped():
	q, fake_bot, started, logged = _check_in_over(queue=[p1], standby=[p3, p1, p4, p5])
	q.release()
	assert q.queue == [p1, p3, p4, p5] and q.standby == []  # a 1v1: p4 and p5 used to vanish
	assert fake_bot.active_queues == [q]
	q.release()
	assert fake_bot.active_queues == [q]


def test_two_people_who_waited_out_a_1v1_check_in_get_their_match():
	q, fake_bot, started, logged = _check_in_over(queue=[p3, p4, p5])
	fake_bot.active_matches.append(_m(q, WAITING_REPORT))  # the first 1v1, being played
	q.next()
	assert started == [[p3, p4]]


@pytest.mark.parametrize("case", ["one short", "started by hand", "another check-in is running", "already starting"])
def test_the_next_match_doesnt_start_when_it_shouldnt(case):
	q, fake_bot, started, logged = _check_in_over(
		queue=[p3] if case == "one short" else [p3, p4], autostart=case != "started by hand",
		starting=[4] if case == "already starting" else [],
	)
	if case == "another check-in is running":
		fake_bot.active_matches.append(_m(q, CHECK_IN))
	q.next()
	assert started == []


@pytest.mark.parametrize("error", [RuntimeError("Discord is down"), EXC.PubobotException("no database")])
def test_trouble_starting_the_next_match_stays_there(error):
	q, fake_bot, started, logged = _check_in_over(queue=[p3, p4], error=error)
	q.next()  # doesn't raise: the caller is the match that just finished checking in
	assert len(logged) == 1 and str(error) in logged[0]


def test_the_next_match_starts_after_this_ones_board_even_if_that_fails():
	steps = []
	_finish_1v1(0, steps=steps)
	assert steps == ["this match", "next match"]
	steps.clear()
	with pytest.raises(RuntimeError):
		_finish_1v1(0, steps=steps, board_fails=True)
	assert steps == ["this match", "next match"]


def test_queue_reset_clears_standby_too():
	"""Otherwise a mod's /queue reset during a check-in could still end in a match."""
	q = _queue(queue=[p1], standby=[p3, p4])
	fake_bot = types.SimpleNamespace(active_queues=[q])
	_run(_extract("bot/queues/pickup_queue.py", ["reset"], {"bot": fake_bot}, cls="PickupQueue")["reset"](q))
	assert q.queue == q.standby == fake_bot.active_queues == []


def _other_queue(priority, queue=(), standby=()):
	return _queue(queue=queue, standby=standby, cfg=types.SimpleNamespace(priority=priority))


def test_playing_a_match_also_takes_you_off_standby_elsewhere():
	"""Left on the 1v1's standby, a player already in a 6v6 went into the next 1v1 too."""
	duel, bigger = _other_queue(0, queue=[p2, p6], standby=[p1, p5]), _other_queue(100, queue=[p1], standby=[p2])
	released, freed = [], []

	async def free(players, priority):  # _release_from_lower_check_ins: test_priority_handoff.py
		freed.append((list(players), priority))

	mine = types.SimpleNamespace(
		cfg=types.SimpleNamespace(priority=50), release_standby=lambda: released.append(1),
		_release_from_lower_check_ins=free,
	)
	fake_bot = types.SimpleNamespace(
		active_queues=[duel, bigger], queue_channels={1: types.SimpleNamespace(queues=[mine, duel, bigger])},
	)
	ns = _extract("bot/match/match.py", ["_priority_cross_queue_cleanup"], {"bot": fake_bot}, cls="Match")
	me = types.SimpleNamespace(casual=False, queue=mine, players=[p1, p2])
	_run(ns["_priority_cross_queue_cleanup"](me, None))
	assert released == [1]
	assert duel.queue == [p6] and duel.standby == [p5]
	assert bigger.queue == [p1] and bigger.standby == [p2]  # higher priority keeps its players
	# p2 won this spot from standby while checking in for a 1v1: that check-in goes on without them
	assert freed == [([p1, p2], 50)]


@pytest.mark.parametrize("state, released", [(CHECK_IN, 1), (WAITING_REPORT, 0)])
def test_a_cancelled_match_only_touches_its_own_standby(state, released):
	"""A forgotten match timing out used to wipe the standby of a newer check-in."""
	calls = []

	async def notice(text):
		pass

	me = types.SimpleNamespace(
		party_code=None, gt=_same, players=[p1, p2], state=state, INIT=0, CHECK_IN=CHECK_IN,
		queue=types.SimpleNamespace(release_standby=lambda: calls.append(1), standby=[p5]),
	)
	ns = _extract("bot/match/match.py", ["cancel"], {
		"bot": types.SimpleNamespace(active_matches=[me]), "DiscordException": RuntimeError, "join_and": " & ".join,
	}, cls="Match")
	_run(ns["cancel"](me, types.SimpleNamespace(notice=notice)))
	assert len(calls) == released and me.queue.standby == [p5]


# ── 10. /rating penalty on a blank rating ────────────────────────────────────

def _set_rating(rating_now, **kw):
	"""The real Rating.set_rating against a fake qc_players row -> (new rating, history row)."""
	written = {}

	async def select_one(cols, table, where):
		return {"rating": rating_now, "deviation": None if rating_now is None else 100}

	async def update(table, data, keys):
		written["player"] = data

	async def insert(table, data):
		written[table] = data

	ns = _extract("bot/stats/rating.py", ["set_rating"], {
		"db": types.SimpleNamespace(select_one=select_one, update=update, insert=insert),
		"time": time, "get_nick": lambda p: p.name,
	}, cls="Rating")
	me = types.SimpleNamespace(channel_id=222, table="qc_players", init_rp=1500, init_deviation=300)
	_run(ns["set_rating"](me, p1, **kw))
	history = written["qc_rating_history"]
	return written["player"]["rating"], (history["rating_before"], history["rating_change"])


def test_penalty_right_after_a_season_reset():
	assert _set_rating(None, penality=100) == (1400, (1500, -100))  # was a TypeError


def test_penalty_and_set_on_a_normal_rating():
	assert _set_rating(1200, penality=100) == (1100, (1200, -100))
	assert _set_rating(1200, rating=1300) == (1300, (1200, 100))
	assert _set_rating(50, penality=100) == (1, (50, -49))
	assert _set_rating(0, penality=-50) == (50, (0, 50))  # history said 1500 -> 50


# ── 11. the saved state ──────────────────────────────────────────────────────

def _payload_type():
	return next(
		ast.literal_eval(n.value) for n in ast.parse(_src("bot/main.py")).body
		if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "_PAYLOAD_TYPE"
	)


@pytest.mark.parametrize("alter_works", [True, False])
def test_saved_state_has_room_for_a_busy_evening(alter_works):
	"""The column held 2000 characters; a 6v6 and a 1v1 together need about 2200."""
	declared, ran, logged = {}, [], []

	async def _ensure_table(table):
		declared.update({c["cname"]: c["ctype"] for c in table["columns"]})

	async def execute(sql):
		ran.append(sql)
		if not alter_works:
			raise RuntimeError("no permission")

	ns = _extract("bot/main.py", ["init_saved_state_table"], {
		"db": types.SimpleNamespace(
			_ensure_table=_ensure_table, execute=execute, types=types.SimpleNamespace(int="BIGINT", text="VARCHAR(2000)"),
		),
		"log": types.SimpleNamespace(error=logged.append), "_PAYLOAD_TYPE": _payload_type(),
	})
	_run(ns["init_saved_state_table"]())  # a failed ALTER never stops the bot from starting
	assert declared["payload"] == _payload_type()                    # new databases
	assert ran == [f"ALTER TABLE `saved_state` MODIFY `payload` {_payload_type()}"]  # existing ones
	assert len(logged) == (0 if alter_works else 1)


def test_a_rolled_back_deploy_can_still_start_on_the_bigger_column():
	"""Older versions compare "VARCHAR(2000)" with the column's type and stop if it isn't a varchar."""
	kind, size = _payload_type().rstrip(")").split("(")
	assert kind == "VARCHAR" and int(size) >= 10000
	assert int(size) * 4 + 2 + 8 + 1 <= 65535  # utf8mb4, plus length bytes, id and null flags: one MySQL row


# ── 12. in the match, not in a queue ─────────────────────────────────────────

def _start_1v1(monkeypatch, queue_started=None, new=None):
	"""Run the real PickupQueue.start for [p1, p2] with p3 left waiting."""
	async def cancel_for(queue, reason):
		pass

	async def ok(*args, **kwargs):
		pass

	monkeypatch.setitem(sys.modules, "bot.queues.recommend", types.SimpleNamespace(cancel_for=cancel_for))
	fake_bot = types.SimpleNamespace(
		Exc=EXC, Match=types.SimpleNamespace(new=new or ok), allow_offline=[], auto_ready={},
		queue_channels={}, active_queues=[], active_matches=[],
	)
	ns = _extract("bot/queues/pickup_queue.py", ["start"], {
		"bot": fake_bot, "log": types.SimpleNamespace(error=lambda text: None), "traceback": traceback,
		"SafeTemplateDict": dict, "distinct": roster_rules.distinct,
	}, cls="PickupQueue")

	async def announce(ctx, members, message=None, exclude=None):
		q.pop_members(*members)
		if queue_started:
			await queue_started(members)

	q = _queue(
		queue=[p1, p2, p3], starting=set(), name="1v1", _match_cfg=dict, _release_from_lower_check_ins=ok,
		qc=types.SimpleNamespace(gt=_same, queue_started=announce),
		cfg=types.SimpleNamespace(size=2, team_size=None, start_direct_msg=None, server=None, priority=0, check_in_timeout=60),
	)
	ctx = types.SimpleNamespace(channel=types.SimpleNamespace(mention="#1v1"))
	return q, lambda players: _run(ns["start"](q, ctx, players=players))


def test_players_are_marked_while_their_match_is_being_created(monkeypatch):
	during = []

	async def new(ctx, queue, players, **cfg):
		during.append(set(queue.starting))

	q, start = _start_1v1(monkeypatch, new=new)
	start([p1, p2])
	assert during == [{1, 2}]
	assert q.starting == set() and q.queue == [p3]


@pytest.mark.parametrize("step", ["announcing it", "creating it"])
def test_a_start_that_fails_puts_everyone_back_and_unmarks_them(monkeypatch, step):
	"""A Discord error while announcing used to leave them in neither the queue nor a match."""
	async def fail(*args, **kwargs):
		raise RuntimeError("Discord is down")

	q, start = _start_1v1(monkeypatch, **({"queue_started": fail} if step == "announcing it" else {"new": fail}))
	with pytest.raises(_BotError, match="back in the queue"):
		start([p1, p2])
	assert sorted(p.id for p in q.queue) == [1, 2, 3] and q.starting == set()


def test_nobody_is_started_twice_at_once(monkeypatch):
	q, start = _start_1v1(monkeypatch)
	q.starting.add(1)
	with pytest.raises(_BotError, match="already starting"):
		start([p1, p3])
	assert q.queue == [p1, p2, p3] and q.starting == {1}  # nothing touched


def test_join_is_refused_while_your_match_is_being_created():
	async def no_ban(ctx, member):
		return 0, None

	six, duel = types.SimpleNamespace(starting=set()), types.SimpleNamespace(starting={1})
	fake_bot = types.SimpleNamespace(
		Exc=EXC, noadds=types.SimpleNamespace(get_user=no_ban), active_matches=[],
		queue_channels={i: types.SimpleNamespace(queues=[q]) for i, q in enumerate((six, duel))},
	)
	ns = _extract("bot/queue_channel.py", ["check_allowed_to_add"], {"bot": fake_bot, "seconds_to_str": str}, cls="QueueChannel")
	qc = types.SimpleNamespace(gt=_same, cfg=types.SimpleNamespace(blacklist_role=None, whitelist_role=None))
	with pytest.raises(EXC.InMatchError):
		_run(ns["check_allowed_to_add"](qc, None, p1))
	assert _run(ns["check_allowed_to_add"](qc, None, p5)) is None


@pytest.mark.parametrize("other, shares, off", [(100, True, True), (100, False, False), (0, True, False)])
def test_a_1v1_created_in_the_same_second_as_the_6v6_gives_way(other, shares, off):
	calls, boards = [], []

	def match(priority, *players):
		return types.SimpleNamespace(
			queue=types.SimpleNamespace(cfg=types.SimpleNamespace(priority=priority)), players=list(players),
		)

	async def release(players, priority):  # what the 6v6 queue does to smaller check-ins
		calls.append((list(players), priority))
		fake_bot.active_matches.remove(duel)

	async def board(ctx):
		boards.append(ctx)

	bigger, duel = match(other, p1 if shares else p5, p3), match(0, p1, p2)
	bigger.queue._release_from_lower_check_ins = release
	fake_bot = types.SimpleNamespace(active_matches=[bigger, duel])
	ns = _extract("bot/match/match.py", ["next_state", "_yielded_to_bigger_match"], {"bot": fake_bot}, cls="Match")
	duel._yielded_to_bigger_match = types.MethodType(ns["_yielded_to_bigger_match"], duel)
	duel.states, duel.CHECK_IN, duel.check_in = [CHECK_IN], CHECK_IN, types.SimpleNamespace(start=board)
	_run(ns["next_state"](duel, "ctx"))
	assert boards == ([] if off else ["ctx"])
	assert calls == ([([p1, p3], 100)] if off else [])


# ── 13. pulling standby in ───────────────────────────────────────────────────

def _pull(during=lambda ci: None, auto_ready=(), db_works=True):
	"""p1 isn't ready at 2/3 of a 1v1 check-in; p3..p5 are on standby. `during`
	runs while the bot waits for their ratings."""
	refreshed = []

	async def get_players(ids):
		assert match.players == [p1, p2]  # the roster waits for this
		during(ci)
		if not db_works:
			raise RuntimeError("database went away")
		return [{"user_id": i, "rating": 0 if i == 3 else 1300} for i in ids if i != 5]

	async def quiet(*args, **kwargs):
		pass

	async def refresh(ctx):
		refreshed.append(1)

	channel = types.SimpleNamespace(send=quiet, mention="#1v1")
	match = types.SimpleNamespace(
		id=1, gt=_same, players=[p1, p2], ratings={1: 1000, 2: 1100},
		queue=types.SimpleNamespace(name="1v1", standby=[p3, p4, p5]),
		qc=types.SimpleNamespace(rating=types.SimpleNamespace(get_players=get_players)),
	)
	ci = types.SimpleNamespace(
		m=match, ready_players={p2}, ready_order=[p2], discarded_players=set(), message=None, _closing=False, refresh=refresh,
	)
	ns = _extract("bot/match/standby.py", ["pull_standby_into_match"], {
		"bot": types.SimpleNamespace(auto_ready=dict.fromkeys(auto_ready, 9e9)), "join_and": " & ".join, "_MAX_STANDBY_PULL": 6,
		"log": types.SimpleNamespace(info=lambda text: None, error=lambda text: None),
		"spawn": lambda coro, name: None, "send_dm": lambda member, text: None,
	})
	_run(ns["pull_standby_into_match"](ci, types.SimpleNamespace(channel=channel, notice=quiet)))
	return match, ci, refreshed


def test_standby_is_pulled_in_with_ratings_and_auto_ready():
	match, ci, refreshed = _pull(auto_ready=[4])
	assert match.players == [p1, p2, p3, p4, p5] and match.queue.standby == []
	assert match.ratings == {1: 1000, 2: 1100, 3: 0, 4: 1300, 5: 1500}
	assert ci.ready_players == {p2, p4} and ci.ready_order == [p2, p4] and refreshed == [1]
	match, ci, refreshed = _pull(db_works=False)  # no ratings, but the race goes on
	assert match.players == [p1, p2, p3, p4, p5] and match.ratings[4] == 1500


def test_the_last_ready_landing_during_the_pull_leaves_the_match_alone():
	"""It went on with p3..p5 in the match but on no team, unable to join anything."""
	match, ci, refreshed = _pull(during=lambda ci: setattr(ci, "_closing", True))
	assert match.players == [p1, p2] and match.queue.standby == [p3, p4, p5] and refreshed == []


def test_someone_leaving_standby_during_the_pull_isnt_pulled_in():
	match, ci, refreshed = _pull(during=lambda ci: ci.m.queue.standby.remove(p3))
	assert match.players == [p1, p2, p4, p5] and match.queue.standby == []
