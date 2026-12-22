# -*- coding: utf-8 -*-
"""Pure helpers for Tuobot's buttons and menus (bot/buttons.py): the fixed
custom ids, the draft pick-menu options and the match id on a result. No
nextcord import, so the test suite can load this file directly.

Every button/menu is a PERSISTENT component: its custom_id never changes, one
handler per id is registered at startup, and a press is routed by WHO pressed
it (exactly like the matching slash command), never by which message it was
on. That keeps old buttons working after a redeploy and means no per-message
state to clean up. The one exception is Rematch: its match is over, so it reads
the match id printed on the result it sits under (match_id_of)."""
import re

QUEUE_JOIN = "tuobot:queue:join"
QUEUE_LEAVE = "tuobot:queue:leave"
QUEUE_ALLOW_OFFLINE = "tuobot:queue:allow_offline"
QUEUE_AUTO_READY = "tuobot:queue:auto_ready"
CHECKIN_READY = "tuobot:checkin:ready"
CHECKIN_NOT_READY = "tuobot:checkin:notready"
DRAFT_PICK = "tuobot:draft:pick"
REPORT_LOSS = "tuobot:report:loss"
REPORT_ABORT = "tuobot:report:abort"
REMATCH = "tuobot:rematch"

ALL_IDS = (
	QUEUE_JOIN, QUEUE_LEAVE, QUEUE_ALLOW_OFFLINE, QUEUE_AUTO_READY,
	CHECKIN_READY, CHECKIN_NOT_READY, DRAFT_PICK, REPORT_LOSS, REPORT_ABORT, REMATCH,
)

# Discord's limits for a select menu.
MAX_OPTIONS = 25
MAX_TEXT = 100


def match_id_of(message) -> int | None:
	"""The match a result message is about, from the "Match id: 123" footer that
	Match.print_rating_results gives it. None if there's no such footer."""
	for embed in getattr(message, "embeds", None) or ():
		if found := re.fullmatch(r"Match id: (\d+)", getattr(embed.footer, "text", None) or ""):
			return int(found[1])
	return None


def _clip(text: str) -> str:
	text = str(text)
	return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + "…"


def _description(rating, positions):
	"""The grey line under a name in the pick menu: "1657 rating • Keeper",
	"1607 rating • Seeker/Keeper", or just one half of it. None = no line."""
	parts = [f"{rating} rating"] if rating is not None else []
	if positions:
		parts.append("/".join(str(p).capitalize() for p in positions))
	return _clip(" • ".join(parts)) if parts else None


def pick_options(players, nick_of, ratings=None, positions_of=None):
	"""Options for the captain's pick menu: [{'label', 'value', 'description'}].

	Highest rated first when ratings are known (else by name), at most 25
	(Discord's limit; anyone beyond that is still pickable with /pick), with
	labels and descriptions cut to 100 characters. The description is the
	player's rating and, when `positions_of` is given, their Quidditch
	position(s) (see _description). `value` is the user id as text, so it
	survives the round trip through Discord."""
	ratings = ratings or {}
	seen = set()
	rows = []
	for p in players:
		if p.id in seen:
			continue
		seen.add(p.id)
		rows.append(p)
	if ratings:
		rows.sort(key=lambda p: (-(ratings.get(p.id) or 0), nick_of(p).lower()))
	else:
		rows.sort(key=lambda p: nick_of(p).lower())
	return [
		dict(
			label=_clip(nick_of(p) or p.id),
			value=str(p.id),
			description=_description(ratings.get(p.id), positions_of(p) if positions_of else ()),
		)
		for p in rows[:MAX_OPTIONS]
	]
