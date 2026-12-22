# -*- coding: utf-8 -*-
"""The Dec 22, 2026 batch: season gems and podiums on /profile, the 1v1 Rematch
button with the all-time record, the DMs about logged errors, commands aimed at
someone who has left the server, and a swap in the instant a check-in ends.

Dependency-free like the rest: real functions are pulled out of the source with
ast and run against small fakes."""
import __future__
import ast
import asyncio
import importlib.util
import re
import sys
import types
from hashlib import md5
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _tree(rel):
	return ast.parse((ROOT / rel).read_text(encoding="utf-8"))


def _find(rel, name, cls=None):
	scope = _tree(rel)
	if cls:
		scope = next(n for n in scope.body if isinstance(n, ast.ClassDef) and n.name == cls)
	return next(n for n in scope.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name)


def _extract(rel, names, ns, cls=None):
	"""Compile just these functions (or classes) into `ns`, decorators dropped."""
	picked = [_find(rel, name, cls) for name in names]
	for node in picked:
		node.decorator_list = []
	code = compile(
		ast.Module(body=picked, type_ignores=[]), str(ROOT / rel), "exec",
		flags=__future__.annotations.compiler_flag, dont_inherit=True,
	)
	exec(code, ns)
	return ns


def _constant(rel, name, ns=None):
	"""The value of a module-level `name = ...`, evaluated in `ns`."""
	node = next(
		n for n in _tree(rel).body
		if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)
	)
	return eval(compile(ast.Expression(node.value), rel, "eval"), ns or {})


def _load(name, rel):
	spec = importlib.util.spec_from_file_location(name, ROOT / rel)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


rules = _load("tuobot_buttons_rules_dec22", "bot/buttons_rules.py")


class _BotError(BaseException):
	pass


EXC = types.SimpleNamespace(**{
	n: type(n, (_BotError,), {}) for n in
	("PermissionError", "ValueError", "InMatchError", "MatchStateError", "NotFoundError")
}, PubobotException=_BotError)


class _P:
	def __init__(self, uid, *roles):
		self.id, self.name, self.mention, self.roles = uid, f"p{uid}", f"<@{uid}>", list(roles)

	def __repr__(self):
		return self.name


p1, p2, p3 = _P(1), _P(2), _P(3)


def _same(text):
	return text


def _run(coro):
	return asyncio.run(coro)


@pytest.fixture
def season(monkeypatch):
	"""Stands in for bot.stats.season, which the commands import when they run."""
	fake = types.SimpleNamespace()
	monkeypatch.setitem(sys.modules, "bot.stats.season", fake)
	return fake


# ── Season honors ────────────────────────────────────────────────────────────

STATS = "bot/commands/stats.py"


class _Icon:
	def __init__(self, key, data):
		self.key, self.data, self.reads = key, data, 0

	def with_size(self, size):
		return self

	async def read(self):
		self.reads += 1
		if self.data is None:
			raise RuntimeError("404")
		return self.data


def _role(name, icon=None, rgb=None):
	return types.SimpleNamespace(
		name=name, icon=icon, colour=types.SimpleNamespace(value=int(bool(rgb)), to_rgb=lambda: rgb), members=[],
	)


def _honors(errors=None):
	return _extract(STATS, ["_champion_season", "_get_role_icon", "_season_honors"], {
		"asyncio": asyncio, "_CHAMPION_ROLE": _constant(STATS, "_CHAMPION_ROLE", {"re": re}), "_role_icon_cache": {},
		"log": types.SimpleNamespace(error=(errors if errors is not None else []).append),
	})


@pytest.mark.parametrize("name, season", [
	("S0: Champion", 0), ("S8: Champion", 8), ("S22: Champion", 22), (" s3 : champion ", 3), ("Season 4 Champion", 4),
	("Champion", None), ("S1: 1v1 Champion", None), ("S1: Champion of memes", None), ("Seeker", None), ("S: Champion", None), (None, None),
])
def test_champion_roles_are_told_by_name(name, season):
	assert _honors()["_champion_season"](_role(name)) == season


def test_gems_come_from_the_roles_and_medals_from_the_podiums(season):
	async def podiums_of(channel_id, user_id):
		assert (channel_id, user_id) == (222, 1)
		return [{"season": 9, "place": 3}, {"season": 5, "place": 2}, {"season": 6, "place": 1}]

	season.podiums_of = podiums_of
	errors, icon, broken = [], _Icon("a", b"gem"), _Icon("b", None)
	ns = _honors(errors)
	player = _P(1, _role("S10: Champion", icon), _role("Seeker"), _role("S3: Champion", "💎", (1, 2, 3)), _role("S6: Champion", broken))
	ctx = types.SimpleNamespace(qc=types.SimpleNamespace(id=222))
	got = [tuple(h.values()) for h in _run(ns["_season_honors"](ctx, player))]
	assert got == [  # gems, then medals; topping the standings and winning the final are separate (S6 has both)
		(3, None, None, (1, 2, 3)), (6, None, None, None), (10, None, b"gem", None), (5, 2, None, None), (6, 1, None, None), (9, 3, None, None),
	]
	assert len(errors) == 1 and "S6: Champion" in errors[0]  # logged, and the card still renders
	_run(ns["_season_honors"](ctx, player))
	assert icon.reads == 1 and broken.reads == 2  # kept once it worked


def test_all_three_places_have_a_medal():
	assert set(_constant("bot/stats/profile_card.py", "MEDAL_COLOURS")) == {1, 2, 3}
	src = ast.unparse(_find("bot/stats/profile_card.py", "_honor_icon"))
	assert "if honor['place']:\n        return _medal(" in src  # no place: a champion's gem


def test_shelf_fits_one_row_or_wraps():
	rows = _extract("bot/stats/profile_card.py", ["shelf_rows"], {})["shelf_rows"]
	assert rows([80, 80, 80], 18, 694) == [[0, 1, 2]]
	assert rows([100] * 5, 10, 320) == [[0, 1, 2], [3, 4]]  # 3 * 100 + 2 * 10 fits exactly
	assert rows([999], 10, 320) == [[0]] and rows([], 10, 320) == []


def test_cards_without_honors_are_untouched():
	src = ast.unparse(_find("bot/stats/profile_card.py", "render_profile_card"))
	assert "if honors:\n        card = _add_shelf(" in src
	assert src.index("_add_shelf(") > src.index("card.alpha_composite(frame")  # last thing drawn


def test_season_end_saves_the_podium_before_the_reset():
	src = ast.unparse(_find(STATS, "season_end"))
	assert src.index("save_podium(ctx.qc.id, season_num") < src.index("bot.stats.reset_channel(")
	assert "enumerate(qualified[:3])" in src
	assert "init_season_podium_table" in ast.unparse(_find("bot/db_init.py", "init_all_tables"))
	for name in ("wipe_channel", "replace_player"):  # a wipe and an account move cover it too
		assert "'season_podium'" in ast.unparse(_find("bot/stats/stats.py", name)), name


class _Podium:
	"""The real /stats podium. `saved` is what's in the table, `shown` the reply's fields."""

	def __init__(self, season, admin=True, saved=(), roles=()):
		self.saved, self.shown = {n + 1: {"user_id": uid} for n, uid in enumerate(saved)}, None

		async def current(channel_id):
			return 9

		async def get_podium(channel_id, number):
			return dict(self.saved)

		async def save_podium(channel_id, number, podium):
			self.saved.update(podium)

		async def reply(embed):
			self.shown = embed.fields

		def check_perms(level):
			if not admin:
				raise EXC.PermissionError("no")

		class Embed:
			def __init__(self, title, colour):
				self.fields = {}

			def add_field(self, name, value, inline):
				self.fields[name] = value

		season.get_current_season_number, season.get_podium, season.save_podium = current, get_podium, save_podium
		self.command = _extract(STATS, ["podium"], {
			**_honors(), "bot": types.SimpleNamespace(Exc=EXC), "get_nick": lambda p: p.name, "Embed": Embed, "Colour": int,
			"find": lambda f, xs: next(filter(f, xs), None), "SEASON_MEDALS": ["1st", "2nd", "3rd"],
		})["podium"]
		self.ctx = types.SimpleNamespace(
			qc=types.SimpleNamespace(id=222, gt=_same), check_perms=check_perms, Perms=types.SimpleNamespace(ADMIN=3),
			reply=reply, channel=types.SimpleNamespace(guild=types.SimpleNamespace(roles=list(roles))),
		)

	def __call__(self, *args, **kwargs):
		_run(self.command(self.ctx, *args, **kwargs))
		return self.shown


def test_podium_shows_and_corrects(season):
	podium = _Podium(season, saved=(1, 2, 3))
	assert podium(4) == {"Final standings": "1st <@1>\n2nd <@2>\n3rd <@3>"}
	podium(4, second=_P(8))
	assert podium.saved == {1: {"user_id": 1}, 2: {"user_id": 8, "nick": "p8"}, 3: {"user_id": 3}}
	podium(4, first=_P(8), second=_P(1))  # swapped
	assert [podium.saved[n]["user_id"] for n in (1, 2, 3)] == [8, 1, 3]


def test_podium_lists_the_champions_separately(season):
	champions = _role("S0: Champion")
	champions.members = [_P(uid) for uid in range(1, 7)]
	roles = [_role("S0: Top 12"), _role("S1: Champion"), champions]
	assert _Podium(season, saved=(1, 9), roles=roles)(0) == {
		"Final standings": "1st <@1>\n2nd <@9>", "💎 S0: Champion": "<@1> <@2> <@3> <@4> <@5> <@6>",
	}
	assert list(_Podium(season, roles=roles)(0)) == ["💎 S0: Champion"]  # nothing saved: still worth showing


@pytest.mark.parametrize("args, admin, error", [
	(dict(season=9), True, "ValueError"),                        # still being played
	(dict(season=3, second=_P(1)), False, "PermissionError"),
	(dict(season=3, second=_P(1)), True, "ValueError"),          # already 1st
	(dict(season=3, second=_P(7), third=_P(7)), True, "ValueError"),
])
def test_podium_refuses(season, args, admin, error):
	podium = _Podium(season, admin=admin, saved=(1, 2, 3))
	before = dict(podium.saved)
	with pytest.raises(getattr(EXC, error)):
		podium(**args)
	assert podium.saved == before and podium.shown is None


def test_podium_says_when_nothing_is_saved(season):
	with pytest.raises(EXC.NotFoundError):
		_Podium(season)(3)


# ── 1v1s: Rematch and the all-time record ────────────────────────────────────

def test_rematch_reads_the_match_id_off_the_result():
	def message(footer):
		return types.SimpleNamespace(embeds=[types.SimpleNamespace(footer=types.SimpleNamespace(text=footer))])

	assert rules.match_id_of(message("Match id: 1234")) == 1234
	for other in (message(None), message("Match id: x"), message("House points"), types.SimpleNamespace(embeds=[]), types.SimpleNamespace(id=1)):
		assert rules.match_id_of(other) is None
	result = ast.unparse(_find("bot/match/match.py", "print_rating_results", cls="Match"))
	assert "embed.set_footer(text=f'Match id: {self.id}')" in result
	assert "maybe(RematchButton() if self.is_duel else None)" in result
	assert "custom_id=ids.REMATCH" in (ROOT / "bot/buttons.py").read_text(encoding="utf-8")
	assert "RematchButton()" in ast.unparse(_find("bot/buttons.py", "register"))  # so it works after a redeploy


class _Rematch:
	"""The real bot.commands.rematch on a server with one finished 1v1, p1 v p2."""

	def __init__(self, blocked=(), here=(p1, p2, p3)):
		self.started, self.public, self.private, self.now = [], [], [], [1000.0]
		self.bot = types.SimpleNamespace(Exc=EXC, auto_ready={})

		async def select_one(columns, table, where):
			return {"queue_id": 5} if where["match_id"] == 77 else None

		async def select(columns, table, where):
			return [{"user_id": 1}, {"user_id": 2}] if where["match_id"] == 77 else []

		async def start(ctx, players):
			self.started.append((players, dict(self.bot.auto_ready)))

		async def allowed(ctx, member, queue):
			if member in blocked:
				raise EXC.InMatchError("You are already in an active match.")

		async def notice(text):
			self.public.append(text)

		async def ignore(embed):
			self.private.append(embed)

		self.ctx = types.SimpleNamespace(
			qc=types.SimpleNamespace(id=222, gt=_same, queues=[types.SimpleNamespace(id=5, start=start)], check_allowed_to_add=allowed),
			channel=types.SimpleNamespace(guild=types.SimpleNamespace(get_member={p.id: p for p in here}.get)),
			notice=notice, ignore=ignore,
		)
		self.ns = _extract("bot/commands/matches.py", ["rematch"], {
			"db": types.SimpleNamespace(select_one=select_one, select=select), "bot": self.bot, "get_nick": lambda p: p.name,
			"find": lambda f, xs: next(filter(f, xs), None), "ok_embed": _same, "time": lambda: self.now[0],
			"_rematch_offers": {}, "_REMATCH_WINDOW": _constant("bot/commands/matches.py", "_REMATCH_WINDOW"),
		})

	def press(self, player, match_id=77):
		self.ctx.author = player
		_run(self.ns["rematch"](self.ctx, match_id))


def test_both_players_press_rematch_and_it_starts():
	r = _Rematch()
	r.press(p1)
	assert r.started == [] and len(r.public) == 1 and "<@2>" in r.public[0]  # p2 is pinged
	r.press(p1)
	assert r.started == [] and len(r.public) == 1 and "<@2>" in r.private[0]  # asking twice pings nobody
	r.press(p2)
	(players, auto_ready), = r.started
	assert set(players) == {p1, p2}
	assert auto_ready == {1: 1060.0, 2: 1060.0}  # both were just here: no check-in
	r.press(p1)
	assert len(r.started) == 1 and "<@2>" in r.public[-1]  # the offer was used up; this is a new one


def test_a_rematch_offer_runs_out():
	r = _Rematch()
	r.press(p1)
	r.now[0] += 301
	r.press(p2)
	assert r.started == [] and "<@1>" in r.public[-1]


@pytest.mark.parametrize("player, setup, error", [
	(p3, {}, "PermissionError"),                       # not their match
	(p1, dict(blocked=[p1]), "InMatchError"),
	(p1, dict(blocked=[p2]), "MatchStateError"),       # about the other player, so it says so
	(p1, dict(here=[p1]), "NotFoundError"),            # the other one left the server
])
def test_rematch_refuses(player, setup, error):
	r = _Rematch(**setup)
	with pytest.raises(getattr(EXC, error)):
		r.press(player)
	assert r.started == r.public == []
	with pytest.raises(EXC.NotFoundError):
		_Rematch().press(p1, match_id=None)


def test_head_to_head_counts_wins_and_skips_aborts():
	seen = []

	async def fetchall(sql, params):
		seen.append((sql, params))
		return [{"winner": 0, "team": 0}, {"winner": 1, "team": 0}, {"winner": 1, "team": 1}]

	ns = _extract("bot/stats/stats.py", ["head_to_head"], {"db": types.SimpleNamespace(fetchall=fetchall)})
	assert _run(ns["head_to_head"](222, 1, 2)) == (2, 1)
	(sql, params), = seen
	assert params == (2, 1, 222) and sql.count("%s") == 3
	assert "m.winner IS NOT NULL" in sql and "WHERE p.match_id = p1.match_id) = 2" in sql  # decided 1v1s only


@pytest.mark.parametrize("record, line", [(None, None), ((0, 0), "Their first 1v1 against each other!"), ((5, 3), "<@1> **5 – 3** <@2>")])
def test_the_record_line(record, line):
	ns = _extract("bot/match/embeds.py", ["head_to_head"], {}, cls="Embeds")
	match = types.SimpleNamespace(head_to_head=record, teams=[[p1], [p2], []], gt=_same)
	assert ns["head_to_head"](types.SimpleNamespace(m=match)) == line


def test_only_real_1v1s_are_duels():
	is_duel = _extract("bot/match/match.py", ["is_duel"], {}, cls="Match")["is_duel"]
	for casual, a, b, expected in ((False, 1, 1, True), (True, 1, 1, False), (False, 6, 6, False), (False, 0, 0, False)):
		assert is_duel(types.SimpleNamespace(casual=casual, teams=[[0] * a, [0] * b, []])) is expected


@pytest.mark.parametrize("ready, boards", [([p1], 1), ([p1, p2], 0)])
def test_no_check_in_board_when_nobody_is_waited_for(ready, boards):
	posted, refreshed = [], []

	async def send(**kwargs):
		posted.append(kwargs)

	async def refresh(ctx):
		refreshed.append(1)

	ns = _extract("bot/match/check_in.py", ["start"], {"CheckInButtons": lambda allow_discard: None}, cls="CheckIn")
	me = types.SimpleNamespace(
		m=types.SimpleNamespace(players=[p1, p2], embeds=types.SimpleNamespace(check_in=lambda waiting: waiting)),
		ready_players=set(ready), allow_discard=True, message=None, _ping_line=lambda waiting: "", refresh=refresh,
	)
	_run(ns["start"](me, types.SimpleNamespace(channel=types.SimpleNamespace(send=send))))
	assert len(posted) == boards and refreshed == [1]


# ── Error DMs ────────────────────────────────────────────────────────────────

ALERTS = "bot/error_alerts.py"


class _Alerts:
	"""The real ErrorAlerts with a clock and an inbox."""

	def __init__(self, owner=1, dm_works=True):
		self.now, self.inbox, self.logged = [100_000.0], [], []

		async def send(text):
			if not dm_works:
				raise RuntimeError("DMs are closed")
			self.inbox.append(text)

		self.ns = _extract(ALERTS, ["kind_of", "alert_text", "ErrorAlerts"], {
			"re": re, "md5": md5, "time": lambda: self.now[0], "ERROR_DM_USER_ID": owner,
			"dc": types.SimpleNamespace(get_user=lambda uid: types.SimpleNamespace(send=send)),
			"log": types.SimpleNamespace(info=self.logged.append),
			**{n: _constant(ALERTS, n) for n in ("QUIET_FOR", "MAX_PER_HOUR", "_IGNORED")},
		})
		self.alerts = self.ns["ErrorAlerts"]()

	def error(self, *texts):
		for text in texts:
			self.alerts.note(text)
		_run(self.alerts.send_waiting())
		got, self.inbox[:] = list(self.inbox), []
		return got


def test_the_same_error_is_dmed_once_an_hour_with_a_count():
	a = _Alerts()
	first, = a.error("save failed for match 17\nDataError: 17", "save failed for match 18\nDataError: 18")
	assert "2 times" in first and "save failed for match 17" in first and "<t:100000:t>" in first
	assert a.error(*[f"save failed for match {n}\nDataError: {n}" for n in range(30)]) == []
	a.now[0] += 3601
	assert a.error() == []  # it stopped: nothing more to say
	again, = a.error("save failed for match 99\nDataError: 99")
	assert "31 times" in again
	assert len(a.error("save failed for match 1\nKeyError: 1", "something else\nDataError: 1")) == 2  # different problems


def test_a_flood_of_errors_stops_after_six():
	a = _Alerts()
	got = [dm for word in "abcdefghij" for dm in a.error(f"problem {word}")]
	assert len(got) == 6 and "stop DMing" in got[-1] and "stop DMing" not in got[-2]
	a.now[0] += 3601
	assert len(a.error("problem z")) == 1


def test_no_news_and_no_owner_mean_no_dm():
	assert _Alerts().error("Skipping an outdated interaction.") == []
	nobody = _Alerts(owner=None)
	nobody.alerts.load(None)
	assert nobody.error("problem") == []


def test_the_first_start_says_that_alerts_are_on():
	a = _Alerts()
	a.alerts.load(None)  # the saved state of a version without alerts
	assert ["Error alerts are on" in dm for dm in a.error("problem")] == [True, False]
	assert a.error() == []
	after = _Alerts()
	after.alerts.load({})  # every later start
	assert after.error() == []


def test_closed_dms_are_not_an_error_about_an_error():
	a = _Alerts(dm_works=False)
	assert a.error("problem") == [] and a.alerts.waiting == {} and len(a.logged) == 1


def test_a_long_error_keeps_its_start_and_end():
	text = _Alerts().ns["alert_text"]("the start\n" + "x" * 9000 + "\nthe end ```", 1, 5)
	assert len(text) < 2000 and "the start" in text and "the end '''" in text and text.count("```") == 2


def test_a_redeploy_doesnt_start_the_hour_over():
	before = _Alerts()
	before.error("problem 1")
	after = _Alerts()
	after.now[0] += 60
	after.alerts.note("problem 2")  # logged while starting up, before the state is loaded
	after.alerts.load(before.alerts.serialize())
	assert after.error() == [] and after.error("problem 3") == []
	before.now[0] += 3601
	assert before.alerts.serialize() == {}


def test_every_logged_error_reaches_the_alerts():
	heard = []
	me = types.SimpleNamespace(loglevel=5, log=None, on_error=heard.append)
	_extract("core/console.py", ["error"], ns := {}, cls="Log")
	ns["error"](me, ValueError("boom"))
	assert heard == ["boom"]  # even with the log level turned down
	assert "log.on_error = error_alerts.note" in (ROOT / ALERTS).read_text(encoding="utf-8")
	main = ast.unparse(_tree("bot/main.py"))
	assert "error_alerts=bot.error_alerts.serialize()" in main and "bot.error_alerts.load(data.get('error_alerts'))" in main
	handlers = [n.name for n in _tree(ALERTS).body if isinstance(n, ast.AsyncFunctionDef)]
	assert handlers == ["on_think", "on_error"]  # its own tick, so a broken step in events.py can't stop it
	assert "spawn(error_alerts.send_waiting()" in ast.unparse(_find(ALERTS, "on_think"))  # a slow Discord can't hold up the tick


def test_a_crash_still_reports_and_still_exits():
	tree = _tree("PUBobot2.py")
	crash = next(n for n in tree.body if isinstance(n, ast.If) and ast.unparse(n.test) == "_crashed")
	attempt, leave = crash.body
	assert isinstance(attempt, ast.Try) and "asyncio.wait_for(_last_words(), timeout=" in ast.unparse(attempt.body[0])
	assert ast.unparse(attempt.handlers[0].type) == "BaseException"
	assert ast.unparse(leave) == "sys.exit(1)"


# ── Someone who left the server ──────────────────────────────────────────────

class _Member(_P):
	nick = None


def _gone():
	"""What a player option holds for someone who isn't on the server: a User,
	which has no nick and no roles."""
	return types.SimpleNamespace(id=9, name="gone_9", mention="<@9>")


def test_a_player_option_with_someone_who_left_is_not_found():
	here = _Member(4)
	guild = types.SimpleNamespace(members=[here], get_member={4: here}.get)
	get_member = _extract("bot/context/context.py", ["get_member"], {
		"Member": _Member, "FakeMember": None, "re": re, "find": lambda f, xs: next(filter(f, xs), None),
	}, cls="Context")["get_member"]
	ctx = types.SimpleNamespace(channel=types.SimpleNamespace(guild=guild))
	assert _run(get_member(ctx, here)) is here
	assert _run(get_member(ctx, _gone())) is None  # was a TypeError in /rank, /profile and others
	assert _run(get_member(ctx, "<@4>")) is here and _run(get_member(ctx, "P4")) is here  # typed names still work


def test_they_can_still_be_banned_and_named():
	get_nick = _extract("core/utils.py", ["get_nick"], {"re": re, "escape_cb": _same})["get_nick"]
	assert get_nick(_gone()) == "gone_9"  # /ban on someone who had just left failed on this
	member = _Member(4)
	member.nick = "[1500] Seeker"
	assert get_nick(member) == "Seeker"


def test_last_game_of_someone_who_left_isnt_somebody_elses():
	async def get_member(player):
		return None

	ns = _extract(STATS, ["last_game"], {"bot": types.SimpleNamespace(Exc=EXC)})
	with pytest.raises(EXC.NotFoundError):
		_run(ns["last_game"](types.SimpleNamespace(qc=types.SimpleNamespace(gt=_same), get_member=get_member), player=_gone()))


# ── A mod swaps someone in just as the last Ready ends the race for the spots ─

@pytest.mark.parametrize("too_late", [False, True])
def test_swapped_in_as_the_race_ends(too_late):
	log, players = [], [p1, p2]

	async def remove_members(player, ctx):
		log.append("off this queue")

	async def refresh_ratings():
		log.append("ratings")
		if too_late:  # the race ended without p3, who is back on standby now
			players.remove(p3)

	async def remove_players(player, reason, skip):
		assert skip is qc  # they may have just been put back on standby here
		log.append("off the others")

	async def show(ctx):
		pass

	def swap_in(old, new):
		log.append("in")
		players[players.index(old)] = new

	qc = types.SimpleNamespace(remove_members=remove_members)
	match = types.SimpleNamespace(state=2, CHECK_IN=1, DRAFT=2, WAITING_REPORT=3, players=players, qc=qc)
	ns = _extract("bot/match/draft.py", ["sub_for"], {"bot": types.SimpleNamespace(remove_players=remove_players)}, cls="Draft")
	draft = types.SimpleNamespace(m=match, _swap_in=swap_in, _refresh_ratings=refresh_ratings, print=show)
	_run(ns["sub_for"](draft, None, p2, p3, force=True))
	assert log == ["in", "off this queue", "ratings"] + ([] if too_late else ["off the others"])
