# -*- coding: utf-8 -*-
"""Season tracking: the season_info table plus helpers to read the current
season number and record a season end, and the season_podium table: the top
three of each finished season's standings, for /profile and /stats podium."""
from __future__ import annotations

import time
from core.database import db


async def init_season_table() -> None:
	"""Create the season_info table if it doesn't exist."""
	await db._ensure_table(dict(
		tname="season_info",
		columns=[
			dict(cname="id",            ctype=db.types.int, autoincrement=True),
			dict(cname="channel_id",    ctype=db.types.int),
			dict(cname="season_number", ctype=db.types.int),
			dict(cname="ended_at",      ctype=db.types.int),
		],
		primary_keys=["id"]
	))


async def get_current_season_number(channel_id: int) -> int:
	"""Return the current season number (1 for first season, increments on each end)."""
	rows = await db.select(['id'], 'season_info', where={'channel_id': channel_id})
	return len(rows) + 1


async def record_season_end(channel_id: int, season_number: int) -> None:
	"""Persist a season-end record."""
	await db.insert('season_info', dict(
		channel_id=channel_id,
		season_number=season_number,
		ended_at=int(time.time()),
	))


# ── Podiums ──────────────────────────────────────────────────────────────────
# season_end saves the top three before it clears the board. Seasons that ended
# before Dec 2026 only have what an admin filled in with /stats podium.

async def init_season_podium_table() -> None:
	"""One row per channel, season and place (1-3)."""
	await db._ensure_table(dict(
		tname="season_podium",
		columns=[
			dict(cname="channel_id", ctype=db.types.int, notnull=True),
			dict(cname="season",     ctype=db.types.int, notnull=True),
			dict(cname="place",      ctype=db.types.int, notnull=True),
			dict(cname="user_id",    ctype=db.types.int, notnull=True),
			dict(cname="nick",       ctype=db.types.str),
			dict(cname="rating",     ctype=db.types.int),
		],
		primary_keys=["channel_id", "season", "place"]
	))


async def save_podium(channel_id: int, season: int, podium: dict[int, dict]) -> None:
	"""Store {place: {user_id, nick, rating}}. A place that's already filled is
	replaced; places left out keep what they had."""
	for place, row in podium.items():
		await db.insert('season_podium', dict(
			channel_id=channel_id, season=season, place=place,
			user_id=row['user_id'], nick=row.get('nick'), rating=row.get('rating'),
		), on_dublicate='replace')


async def get_podium(channel_id: int, season: int) -> dict[int, dict]:
	"""{place: row} of one season; empty when nothing was saved for it."""
	rows = await db.select(
		['place', 'user_id', 'nick', 'rating'], 'season_podium', where={'channel_id': channel_id, 'season': season}
	)
	return {r['place']: r for r in rows}


async def podiums_of(channel_id: int, user_id: int) -> list[dict]:
	"""Every podium place one player has taken on this channel: [{season, place}]."""
	return await db.select(['season', 'place'], 'season_podium', where={'channel_id': channel_id, 'user_id': user_id})
