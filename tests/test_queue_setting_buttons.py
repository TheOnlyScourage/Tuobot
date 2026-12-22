# -*- coding: utf-8 -*-
"""Allow offline and Auto ready buttons under every queue update (Dec 2026),
next to Join and Leave.

They run the same code as /allow_offline and /auto_ready
(bot.commands.allow_offline / auto_ready, through run_slash like every
button), so the button and the typed command can't drift apart. Both answer
privately. The Auto ready button gives the usual 10 minutes (less if the
queue's max_auto_ready is lower) and a second press switches it off.

The real functions are pulled out of bot/commands/misc.py with ast and run
against fakes, so the suite needs nothing but pytest."""
import __future__
import ast
import asyncio
import time
import types
from datetime import timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _tree(rel):
	return ast.parse((ROOT / rel).read_text(encoding="utf-8"))


def _class(tree, name):
	return next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)


def _func(scope, name):
	return next(n for n in ast.walk(scope) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


# ── wiring ───────────────────────────────────────────────────────────────────

def _buttons():
	"""QueueButtons' buttons in order: (method, custom_id, label, what it runs)."""
	cls = _class(_tree("bot/buttons.py"), "QueueButtons")
	rows = []
	for fn in (n for n in cls.body if isinstance(n, ast.AsyncFunctionDef)):
		deco = next(d for d in fn.decorator_list if isinstance(d, ast.Call))
		kw = {k.arg: k.value for k in deco.keywords}
		call = next(n for n in ast.walk(fn) if isinstance(n, ast.Call) and ast.unparse(n.func) == "_slash")
		rows.append((fn.name, ast.unparse(kw["custom_id"]), ast.literal_eval(kw["label"]), ast.unparse(call)))
	return rows


def test_queue_update_has_four_buttons_in_order():
	assert [(m, cid, label) for m, cid, label, _ in _buttons()] == [
		("join", "ids.QUEUE_JOIN", "Join"),
		("leave", "ids.QUEUE_LEAVE", "Leave"),
		("allow_offline", "ids.QUEUE_ALLOW_OFFLINE", "Allow offline"),
		("auto_ready", "ids.QUEUE_AUTO_READY", "Auto ready"),
	]


def test_buttons_run_the_same_code_as_the_commands():
	runs = {m: call for m, _, _, call in _buttons()}
	assert runs["allow_offline"] == "_slash(interaction, bot.commands.allow_offline)"
	assert runs["auto_ready"] == "_slash(interaction, bot.commands.auto_ready, toggle=True)"
	slash = _tree("bot/context/slash/commands.py")
	assert ast.unparse(_func(slash, "_allow_offline").body[-1]) == (
		"await run_slash(bot.commands.allow_offline, interaction=interaction)"
	)
	assert ast.unparse(_func(slash, "_auto_ready").body[-1]) == (
		"await run_slash(bot.commands.auto_ready, interaction=interaction, duration=duration)"
	)


def test_new_ids_are_registered_and_stable():
	tree = _tree("bot/buttons_rules.py")
	consts = {
		t.id: ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
		for t in n.targets if isinstance(t, ast.Name) and isinstance(n.value, ast.Constant)
	}
	assert consts["QUEUE_ALLOW_OFFLINE"] == "tuobot:queue:allow_offline"
	assert consts["QUEUE_AUTO_READY"] == "tuobot:queue:auto_ready"
	all_ids = next(n.value for n in tree.body if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "ALL_IDS")
	assert {"QUEUE_ALLOW_OFFLINE", "QUEUE_AUTO_READY"} <= {ast.unparse(e) for e in all_ids.elts}


# ── behaviour (the real functions, run against fakes) ────────────────────────

class _BadInput(Exception):
	pass


def _parse_duration(text):  # stands in for core.utils.parse_duration
	known = {"10m": timedelta(minutes=10), "1h": timedelta(hours=1), "2m": timedelta(minutes=2), "inf": 0}
	if text not in known:
		raise ValueError(text)
	return known[text]


def _load(fake_bot):
	tree = _tree("bot/commands/misc.py")
	keep = [
		n for n in tree.body
		if (isinstance(n, ast.AsyncFunctionDef) and n.name in ("allow_offline", "auto_ready"))
		or (isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) in ("AUTO_READY_DEFAULT", "_AUTO_READY_OFF"))
	]
	assert len(keep) == 4
	ns = dict(
		bot=fake_bot, timedelta=timedelta, time=time.time, parse_duration=_parse_duration,
		ok_embed=lambda text: ("ok", text),
	)
	code = compile(
		ast.Module(body=keep, type_ignores=[]), "bot/commands/misc.py", "exec",
		flags=__future__.annotations.compiler_flag, dont_inherit=True,
	)
	exec(code, ns)
	return ns


def _setup(max_auto_ready=None):
	fake_bot = types.SimpleNamespace(
		allow_offline=[], auto_ready={}, Exc=types.SimpleNamespace(ValueError=_BadInput),
	)
	said = []

	async def ignore(**kw):
		said.append(kw["embed"][1])

	ctx = types.SimpleNamespace(
		author=types.SimpleNamespace(id=7), ignore=ignore,
		qc=types.SimpleNamespace(cfg=types.SimpleNamespace(max_auto_ready=max_auto_ready)),
	)
	return _load(fake_bot), fake_bot, ctx, said


def _run(coro):
	return asyncio.run(coro)


def test_allow_offline_switches_on_then_off_privately():
	ns, fake_bot, ctx, said = _setup()
	_run(ns["allow_offline"](ctx))
	assert fake_bot.allow_offline == [7] and "**on** until the next match" in said[-1]
	_run(ns["allow_offline"](ctx))
	assert fake_bot.allow_offline == [] and "**off**" in said[-1]


def test_auto_ready_button_turns_on_for_ten_minutes_then_off():
	ns, fake_bot, ctx, said = _setup()
	_run(ns["auto_ready"](ctx, toggle=True))
	assert 590 < fake_bot.auto_ready[7] - time.time() <= 600
	assert "**0:10:00**" in said[-1] and "Press **Auto ready** again to turn it off." in said[-1]
	_run(ns["auto_ready"](ctx, toggle=True))
	assert 7 not in fake_bot.auto_ready and said[-1] == "Auto-ready is **off**."


def test_typed_command_keeps_its_behaviour():
	ns, fake_bot, ctx, said = _setup()
	_run(ns["auto_ready"](ctx))  # no duration: 10 minutes, no button hint
	assert "**0:10:00**" in said[-1] and "Press" not in said[-1]
	_run(ns["auto_ready"](ctx))  # running it again refreshes, it doesn't switch off
	assert 7 in fake_bot.auto_ready
	_run(ns["auto_ready"](ctx, duration="1h"))
	assert 3590 < fake_bot.auto_ready[7] - time.time() <= 3600 and "**1:00:00**" in said[-1]
	_run(ns["auto_ready"](ctx, duration="OFF "))
	assert 7 not in fake_bot.auto_ready and said[-1] == "Auto-ready is **off**."
	for bad in ("inf", "soon"):
		with pytest.raises(_BadInput):
			_run(ns["auto_ready"](ctx, duration=bad))
	assert 7 not in fake_bot.auto_ready


def test_queue_limit_caps_the_button_and_rejects_longer_typed_times():
	ns, fake_bot, ctx, said = _setup(max_auto_ready=300)
	_run(ns["auto_ready"](ctx, toggle=True))  # the button fits under a 5-minute limit
	assert 290 < fake_bot.auto_ready[7] - time.time() <= 300 and "**0:05:00**" in said[-1]
	with pytest.raises(_BadInput, match="0:05:00"):
		_run(ns["auto_ready"](ctx, duration="1h"))
	_run(ns["auto_ready"](ctx, duration="2m"))
	assert 110 < fake_bot.auto_ready[7] - time.time() <= 120

# ── offline immunity ends with the next match (Dec 2026) ─────────────────────
# PickupQueue.start hands it back after the match is created, so a failed
# check-in keeps it. An ordinary full match then ended it, but two cases never
# did: a queue with check-in off, and a match a mod started early with fewer
# players than the queue holds.

def test_check_in_completing_ends_immunity_and_auto_ready():
	fn = _func(_class(_tree("bot/match/check_in.py"), "CheckIn"), "_finish")
	p1, p2, p3, p4 = (types.SimpleNamespace(id=i) for i in (1, 2, 3, 4))
	priority = lambda n: types.SimpleNamespace(priority=n)  # noqa: E731
	six = types.SimpleNamespace(queue=[p4], standby=[], cfg=priority(100))  # p4 still waits for the 6v6
	fake_bot = types.SimpleNamespace(
		auto_ready={1: 9e9, 2: 9e9, 99: 9e9}, allow_offline=[1, 3, 4, 99],
		active_queues=[six], queue_channels={6: types.SimpleNamespace(queues=[six])},
	)
	ns = {"bot": fake_bot, "DiscordException": Exception}
	code = compile(
		ast.Module(body=[fn], type_ignores=[]), "bot/match/check_in.py", "exec",
		flags=__future__.annotations.compiler_flag, dont_inherit=True,
	)
	exec(code, ns)
	steps = []

	async def next_state(ctx):
		steps.append(ctx)

	async def start_next():  # the next match, if standby filled the queue (test_review_fixes.py)
		pass

	me = types.SimpleNamespace(
		ready_players=set(), ready_order=[p1], message=None,
		m=types.SimpleNamespace(
			players=[p1, p2, p3, p4], next_state=next_state,
			queue=types.SimpleNamespace(cfg=priority(0), start_next=start_next),
		),
	)
	asyncio.run(ns["_finish"](me, "ctx"))
	assert fake_bot.allow_offline == [4, 99]  # p4 is still in the 6v6 queue; 99 isn't in this match
	assert fake_bot.auto_ready == {99: 9e9}
	assert steps == ["ctx"]


def test_no_check_in_match_doesnt_hand_immunity_back():
	start = _func(_class(_tree("bot/queues/pickup_queue.py"), "PickupQueue"), "start")
	guarded = [n for n in ast.walk(start) if isinstance(n, ast.If) and "saved_offline" in ast.unparse(n.body[0])]
	assert len(guarded) == 1 and ast.unparse(guarded[0].test) == "not created or self.cfg.check_in_timeout"
	assert "created = True" in ast.unparse(start)

# ── the 4 AM sweep resets immunity; Leave is red (Dec 2026) ──────────────────

def test_leave_button_is_red():
	cls = _class(_tree("bot/buttons.py"), "QueueButtons")
	styles = {}
	for fn in (n for n in cls.body if isinstance(n, ast.AsyncFunctionDef)):
		deco = next(d for d in fn.decorator_list if isinstance(d, ast.Call))
		styles[fn.name] = next(ast.unparse(k.value) for k in deco.keywords if k.arg == "style")
	assert styles["leave"] == "nextcord.ButtonStyle.danger"
	assert styles["join"] == "nextcord.ButtonStyle.success"


def _reset_fn(fake_bot, logged):
	fn = _func(_class(_tree("bot/queues/daily_clear.py"), "DailyClear"), "_reset_offline_immunity")
	fn.decorator_list = []  # @staticmethod: run it as a plain function
	ns = {"bot": fake_bot, "log": types.SimpleNamespace(info=logged.append)}
	code = compile(
		ast.Module(body=[fn], type_ignores=[]), "bot/queues/daily_clear.py", "exec",
		flags=__future__.annotations.compiler_flag, dont_inherit=True,
	)
	exec(code, ns)
	return ns["_reset_offline_immunity"]


def test_daily_sweep_resets_immunity_except_players_in_a_check_in():
	in_check_in = types.SimpleNamespace(id=2)
	immune = [1, 2, 3]
	fake_bot = types.SimpleNamespace(
		allow_offline=immune,
		active_matches=[types.SimpleNamespace(players=[in_check_in], state=1, INIT=0, CHECK_IN=1)],
	)
	logged = []
	_reset_fn(fake_bot, logged)()
	assert fake_bot.allow_offline == [2] and fake_bot.allow_offline is immune  # emptied in place
	assert logged == ["[daily_clear] reset offline immunity for 2 player(s)"]
	logged.clear()
	_reset_fn(fake_bot, logged)()  # nothing left to reset: no log line
	assert fake_bot.allow_offline == [2] and logged == []


def test_sweep_runs_the_reset_after_every_channel():
	clear_all = _func(_class(_tree("bot/queues/daily_clear.py"), "DailyClear"), "clear_all")
	last = clear_all.body[-1]
	assert isinstance(last, ast.Try) and ast.unparse(last.body[0]) == "self._reset_offline_immunity()"
	assert isinstance(clear_all.body[-2], ast.For)  # after the per-channel loop, so one bad channel can't skip it


def test_allow_offline_reply_mentions_the_daily_reset():
	ns, fake_bot, ctx, said = _setup()
	_run(ns["allow_offline"](ctx))
	assert said[-1] == "Your offline immunity is **on** until the next match or the daily queue reset."
