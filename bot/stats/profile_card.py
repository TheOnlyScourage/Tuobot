# -*- coding: utf-8 -*-
"""
PNG profile card renderer for /profile — Mee6-style rank card, Q6 flavour.

Pure functions of their inputs: this module imports only Pillow + stdlib and
touches no Discord or database objects, so it's testable standalone (same
philosophy as mmr_engine / captain_selection). The /profile command in
bot/commands/stats.py gathers the data and calls render_profile_card();
aggregate_encounters() shapes the teammate/nemesis inputs from the joined
match rows.

Card anatomy (900x300):
  - house-themed gradient + accent bar + ghosted house-emblem watermark
    (the server's emoji art; big-initial fallback)
  - circular avatar (or initials disc) with accent ring
  - nick, "{House} • {Position}" subtitle
  - right block: current rating (big), rank name in rank colour, all-time peak
  - stats row: all-time W-L-D, win rate, current streak (+ best-ever note)
  - rating sparkline (last ~20 history points, spanning seasons)
  - most-teamed-with + nemesis footer, "Since <month>" footnote
  - career milestone frame: from 50 ranked matches the avatar sits in a
    painted frame (assets/frame_<style>.png) instead of the accent ring:
    bronze 50, silver 100, gold 250, gold with the Snitch 500, crowned
    champion 1000
  - season honors: a shelf under the card (one more strip of SHELF_H pixels)
    with a gem for every season won and a medal for every top-three finish;
    players with neither keep the plain card

Rendering note: Pillow's ImageDraw does NOT alpha-blend — drawing an RGBA
colour writes that alpha into the pixels instead of compositing. Every
translucent element (watermark, sparkline fill, panel border) therefore goes
on a separate overlay that gets alpha_composite()d onto the card; only fully
opaque strokes are drawn directly.

Fonts: DejaVu Sans (regular + bold) bundled in assets/fonts/ — stick to
basic-latin glyphs here, DejaVu has no colour emoji.
"""

import io
import warnings
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

CARD_W, CARD_H = 900, 300

# ── Career milestone frames ──────────────────────────────────────────────────
# From the first milestone on, the avatar sits in a painted frame that
# upgrades as the all-time ranked-match count crosses each milestone.
# Thresholds MIRROR bot/stats/milestones.MATCH_MILESTONES — a committed test
# (tests/test_profile_frames.py) keeps the two in sync via ast, since CI
# can't import this module (no PIL there), and checks every frame PNG is in
# the repo.
REGALIA_TIERS = (
	(1000, 'champion'),
	(500,  'gold_double'),
	(250,  'gold'),
	(100,  'silver'),
	(50,   'bronze'),
)

# The art: assets/frame_<style>.png. All five share ONE geometry, so the code
# treats them alike: a FRAME_CANVAS-square transparent PNG with the avatar
# opening centred on the canvas, FRAME_OPENING being the smallest circle
# that covers the whole opening (each frame's Bludger overlaps its bottom on
# purpose). Replacement art has to be scaled and centred the same way.
_FRAME_DIR = Path(__file__).resolve().parents[2] / 'assets'
FRAME_CANVAS = 400
FRAME_OPENING = 110

# Where the avatar goes on the card. A framed avatar is drawn a little smaller
# than a bare one: the champion frame's wings are the widest art, and at this
# size they still clear the text column at x=190. FRAME_SIZE is even so the
# opening lands on the avatar's centre to the pixel.
AVATAR_CENTRE = (100, 150)
AVATAR_R = 60          # bare card: under 50 ranked matches
FRAME_SIZE = 190       # the frame canvas on the card: opening radius ≈ 52
FRAMED_AVATAR_R = 54   # the opening + 2px tucked under the frame's ring


@lru_cache(maxsize=8)
def _frame(style: str):
	"""The painted frame for a milestone style, sized for the card, or None
	when its PNG is missing or unreadable: the card then falls back to the
	plain accent ring (and tests/test_profile_frames.py fails in CI)."""
	path = _FRAME_DIR / f'frame_{style}.png'
	try:
		art = Image.open(path).convert('RGBA')
	except Exception as e:
		warnings.warn(f"[profile_card] can't load {path.name}: {e!r}", stacklevel=2)
		return None
	return art.resize((FRAME_SIZE, FRAME_SIZE), Image.Resampling.LANCZOS)


def regalia_style(career_matches: int) -> str | None:
	"""Frame style earned by an all-time ranked-match count (None below the
	first milestone — a bare card is itself the starting tier)."""
	for threshold, style in REGALIA_TIERS:
		if career_matches >= threshold:
			return style
	return None

# ── Season honors shelf ──────────────────────────────────────────────────────
# A season's champions are the six who won its final. Their gem is the icon of
# the role they got for it ("S3: Champion"), passed in as bytes by the command.
# The top three of a season's final standings get a medal, drawn here.
SHELF_H = 58
SHELF_LEFT, SHELF_RIGHT = 190, 884   # starts at the card's text column
# (icon, font size, gap between honors): whichever needs the fewest rows is
# used, the biggest first.
SHELF_SIZES = ((44, 20, 18), (38, 17, 14), (32, 15, 12))
MEDAL_COLOURS = {1: (255, 203, 64), 2: (200, 208, 218), 3: (205, 127, 50)}
GEM_COLOUR = (120, 205, 250)         # a gem without an icon or role colour

# Default font location: <repo root>/assets/fonts
_FONT_DIR = Path(__file__).resolve().parents[2] / 'assets' / 'fonts'

# house → (bg_top, bg_bottom, accent) — dark crest palettes that keep white
# text readable; None = houseless neutral (Tuobot blurple accent).
HOUSE_THEMES = {
	'Gryffindor': ((74, 10, 12),  (38, 4, 5),    (211, 166, 37)),
	'Slytherin':  ((15, 46, 28),  (7, 26, 16),   (192, 201, 196)),
	'Ravenclaw':  ((14, 26, 64),  (7, 14, 36),   (148, 107, 45)),
	'Hufflepuff': ((55, 46, 41),  (32, 27, 24),  (236, 185, 57)),
	None:         ((43, 45, 49),  (30, 31, 34),  (114, 137, 218)),
}

# rank name (parsed from the RANK_EMOJIS names) → badge colour.
RANK_COLOURS = {
	'Chad':     (96, 125, 139),
	'Wood':     (139, 90, 43),
	'Iron':     (150, 156, 160),
	'Bronze':   (205, 127, 50),
	'Silver':   (192, 192, 192),
	'Gold':     (255, 215, 0),
	'Platinum': (176, 196, 222),   # icy steel-blue, after the crest art
	'Diamond':  (78, 226, 236),
	'Champion': (224, 17, 95),
	'Star':     (255, 241, 118),
}

WHITE = (255, 255, 255)
GREY  = (148, 155, 164)
GREEN = (87, 242, 135)
RED   = (237, 66, 69)

SPARK_PANEL = (190, 232, 560, 284)
SPARK_POINTS = 20


# ══════════════════════════════════════════════════════════════════════════════
#  Pure data shaping (card inputs from joined match rows)
# ══════════════════════════════════════════════════════════════════════════════

def aggregate_encounters(rows) -> tuple[tuple | None, tuple | None]:
	"""Reduce joined player-match rows into the (teammate, nemesis) card inputs.

	`rows`: dicts with other_id, other_nick, same_team (truthy), winner
	(0/1/None) and my_team (0/1), ordered chronologically so the latest nick
	for a player wins.

	teammate = most games together on the same team → (nick, count)
	nemesis  = the opponent who has beaten us the most → (nick, my_wins,
	my_losses); ties broken by worst net record. None until somebody has
	actually beaten us. Draws and unranked matches (winner NULL) count for
	the teammate tally but not for the nemesis W-L.
	"""
	mates: dict[int, list] = {}   # other_id -> [nick, games_together]
	foes:  dict[int, list] = {}   # other_id -> [nick, my_wins_vs, my_losses_vs]
	for r in rows:
		if r['same_team']:
			entry = mates.setdefault(r['other_id'], [r['other_nick'], 0])
			entry[0] = r['other_nick']
			entry[1] += 1
		else:
			entry = foes.setdefault(r['other_id'], [r['other_nick'], 0, 0])
			entry[0] = r['other_nick']
			if r['winner'] is not None:
				if r['winner'] == r['my_team']:
					entry[1] += 1
				else:
					entry[2] += 1

	teammate = None
	if mates:
		nick, count = max(mates.values(), key=lambda v: v[1])
		teammate = (nick, count)

	nemesis = None
	beat_us = [v for v in foes.values() if v[2] > 0]
	if beat_us:
		nick, w, losses = max(beat_us, key=lambda v: (v[2], v[2] - v[1]))
		nemesis = (nick, w, losses)

	return teammate, nemesis


def summarize_results(rows) -> dict:
	"""Reduce a player's chronological match rows into all-time card numbers.

	`rows`: dicts with winner (0/1/None), team (0/1), ranked (truthy) and at
	(unix ts), ordered chronologically.

	Only RANKED rows count toward the record and the best win streak;
	unranked rows are skipped entirely. Winner-NULL ranked rows are ABORTS
	(Q6 has no draws): they're tallied in the third record slot (kept under
	the `draws` name for schema continuity) but are INVISIBLE to streaks —
	a cancelled match doesn't break momentum. `first_at` is the earliest
	appearance of ANY kind — "playing since" includes unranked days.

	Returns dict(wins, losses, draws, best_streak, first_at) with first_at
	None when there are no rows at all; `draws` is the ABORT count.
	"""
	wins = losses = draws = 0
	best_streak = cur_streak = 0
	first_at = None
	for r in rows:
		at = r.get('at')
		if at is not None and (first_at is None or at < first_at):
			first_at = at
		if not r.get('ranked'):
			continue
		winner = r['winner']
		if winner is None:
			draws += 1
		elif winner == r['team']:
			wins += 1
			cur_streak += 1
			best_streak = max(best_streak, cur_streak)
		else:
			losses += 1
			cur_streak = 0
	return dict(wins=wins, losses=losses, draws=draws, best_streak=best_streak, first_at=first_at)


# ══════════════════════════════════════════════════════════════════════════════
#  Rendering helpers
# ══════════════════════════════════════════════════════════════════════════════

@lru_cache(maxsize=32)
def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
	return ImageFont.truetype(path, size)


def _fonts(font_dir: Path):
	reg  = str(font_dir / 'DejaVuSans.ttf')
	bold = str(font_dir / 'DejaVuSans-Bold.ttf')
	return (
		lambda size: _font(reg, size),
		lambda size: _font(bold, size),
	)


def _truncate(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
	if draw.textlength(text, font=font) <= max_w:
		return text
	while text and draw.textlength(text + '…', font=font) > max_w:
		text = text[:-1]
	return text + '…'


def _gradient(top, bottom) -> Image.Image:
	"""Vertical two-colour gradient base."""
	base = Image.new('RGB', (CARD_W, CARD_H))
	for y in range(CARD_H):
		t = y / (CARD_H - 1)
		base.paste(
			tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)),
			(0, y, CARD_W, y + 1)
		)
	return base.convert('RGBA')


def _spark_coords(history) -> list[tuple[float, float]] | None:
	"""Panel-space polyline coordinates for the last SPARK_POINTS ratings,
	or None when there aren't at least two points to connect."""
	points = list(history)[-SPARK_POINTS:]
	if len(points) < 2:
		return None
	x0, y0, x1, y1 = SPARK_PANEL
	lo, hi = min(points), max(points)
	span = (hi - lo) or 1
	pad_x, pad_y = 10, 8
	w = (x1 - x0) - 2 * pad_x
	h = (y1 - y0) - 2 * pad_y
	return [
		(
			x0 + pad_x + (w * i / (len(points) - 1)),
			y1 - pad_y - (h * (val - lo) / span),
		)
		for i, val in enumerate(points)
	]


def _paste_avatar(card, draw, avatar_bytes, nick, accent, bold, radius=AVATAR_R, ring=True):
	"""Circular avatar centred on AVATAR_CENTRE, or an initials disc fallback.
	ring=False when a milestone frame goes on top: its own ring hides the edge."""
	cx, cy = AVATAR_CENTRE
	box = (cx - radius, cy - radius, cx + radius, cy + radius)
	size = 2 * radius
	if avatar_bytes:
		try:
			av = Image.open(io.BytesIO(avatar_bytes)).convert('RGBA').resize((size, size))
			mask = Image.new('L', (size, size), 0)
			ImageDraw.Draw(mask).ellipse((0, 0, size, size), fill=255)
			card.paste(av, box[:2], mask)
		except Exception:
			avatar_bytes = None
	if not avatar_bytes:
		draw.ellipse(box, fill=tuple(c // 2 for c in accent))
		initials = (nick[:2] or '??').upper()
		f = bold(40)
		tw = draw.textlength(initials, font=f)
		draw.text((box[0] + (size - tw) / 2, box[1] + size / 2 - 26), initials, font=f, fill=WHITE)
	if ring:
		draw.ellipse(box, outline=accent, width=4)


def _shade(colour, amount: float):
	"""Towards white (amount > 0) or black (amount < 0)."""
	target = 255 if amount > 0 else 0
	return tuple(round(c + (target - c) * abs(amount)) for c in colour)


@lru_cache(maxsize=64)
def _drawn_gem(colour, size: int) -> Image.Image:
	"""A cut gem in one colour: for a champion role without its own icon, or
	when Discord can't be reached for it. Drawn at 4x and scaled down, since
	ImageDraw's edges aren't smooth."""
	k = size * 4 / 100
	art = Image.new('RGBA', (size * 4, size * 4), (0, 0, 0, 0))
	d = ImageDraw.Draw(art)
	a, b, c, e = (24, 14), (50, 14), (76, 14), (96, 38)          # table, then the right point
	f, g, h, tip = (4, 38), (32, 38), (68, 38), (50, 92)
	for points, amount in (
		((a, f, g), .15), ((a, b, g), .55), ((b, g, h), .8), ((b, c, h), .4), ((c, h, e), -.05),
		((f, g, tip), -.1), ((g, h, tip), .3), ((h, e, tip), -.35),
	):
		d.polygon([(x * k, y * k) for x, y in points], fill=_shade(colour, amount))
	return art.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=32)
def _medal(place: int, size: int, font_path: str) -> Image.Image:
	"""A podium medal: a numbered disc on a ribbon."""
	metal = MEDAL_COLOURS.get(place, MEDAL_COLOURS[3])
	s = size * 4
	k = s / 100
	art = Image.new('RGBA', (s, s), (0, 0, 0, 0))
	d = ImageDraw.Draw(art)
	for points, colour in (
		(((22, 2), (44, 2), (60, 42), (40, 46)), (176, 42, 55)),
		(((78, 2), (56, 2), (40, 42), (60, 46)), (222, 72, 84)),
	):
		d.polygon([(x * k, y * k) for x, y in points], fill=colour)
	d.ellipse([v * k for v in (20, 36, 80, 96)], fill=_shade(metal, -.35))
	d.ellipse([v * k for v in (24, 40, 76, 92)], fill=metal)
	d.ellipse([v * k for v in (30, 46, 70, 86)], fill=_shade(metal, .35))
	d.text((50 * k, 66 * k), str(place), font=_font(font_path, round(32 * k)), fill=_shade(metal, -.65), anchor='mm')
	return art.resize((size, size), Image.Resampling.LANCZOS)


def _honor_icon(honor: dict, size: int, font_path: str) -> Image.Image:
	"""The picture for one honor: a medal, the champion role's own gem, or a
	drawn gem in the role's colour."""
	if honor['place']:
		return _medal(honor['place'], size, font_path)
	if honor.get('icon'):
		try:
			gem = Image.open(io.BytesIO(honor['icon'])).convert('RGBA')
			gem.thumbnail((size, size), Image.Resampling.LANCZOS)
			if gem.width < size and gem.height < size:  # a small upload: thumbnail() only shrinks
				scale = size / max(gem.size)
				gem = gem.resize((round(gem.width * scale), round(gem.height * scale)), Image.Resampling.LANCZOS)
			square = Image.new('RGBA', (size, size), (0, 0, 0, 0))
			square.paste(gem, ((size - gem.width) // 2, (size - gem.height) // 2))
			return square
		except Exception as e:
			warnings.warn(f"[profile_card] unreadable icon for S{honor['season']}: {e!r}", stacklevel=2)
	return _drawn_gem(tuple(honor.get('colour') or GEM_COLOUR), size)


def shelf_rows(widths, gap: int, room: int) -> list[list[int]]:
	"""Split honors into rows: indexes of `widths` (gap-separated, in order)
	so that every row fits in `room`."""
	rows, used = [], 0
	for i, w in enumerate(widths):
		if rows and used + gap + w <= room:
			rows[-1].append(i)
			used += gap + w
		else:
			rows.append([i])
			used = w
	return rows


def _add_shelf(card: Image.Image, honors, accent, bg_bottom, regular, bold) -> Image.Image:
	"""The finished card with the season honors under it (see SHELF_SIZES)."""
	probe = ImageDraw.Draw(card)
	labels = [f"S{h['season']}" for h in honors]
	options = []
	for icon, font_size, gap in SHELF_SIZES:
		font = bold(font_size)
		widths = [icon + 5 + probe.textlength(text, font=font) for text in labels]
		options.append((shelf_rows(widths, gap, SHELF_RIGHT - SHELF_LEFT), icon, font, gap, widths))
	rows, icon, font, gap, widths = min(options, key=lambda o: len(o[0]))  # the first of equals is the biggest
	pitch = icon + 8
	height = max(SHELF_H, len(rows) * pitch + 12)

	tall = Image.new('RGBA', (CARD_W, CARD_H + height), (*_shade(bg_bottom, .07), 255))
	tall.paste(card, (0, 0))
	draw = ImageDraw.Draw(tall)
	draw.line((0, CARD_H, CARD_W, CARD_H), fill=_shade(accent, -.35), width=2)
	gems = sum(1 for h in honors if not h['place'])
	title = "SEASON CHAMPION" if gems == len(honors) else "SEASON HONORS" if gems else "SEASON PODIUM"
	middle = CARD_H + 1 + height / 2
	draw.text((16, middle), title, font=regular(15), fill=GREY, anchor='lm')
	top = middle - len(rows) * pitch / 2 + pitch / 2
	for n, row in enumerate(rows):
		x, y = SHELF_LEFT, top + n * pitch
		for i in row:
			tall.alpha_composite(_honor_icon(honors[i], icon, font.path), (round(x), round(y - icon / 2)))
			draw.text((x + icon + 5, y), labels[i], font=font, fill=WHITE, anchor='lm')
			x += widths[i] + gap
	return tall


# ══════════════════════════════════════════════════════════════════════════════
#  The card
# ══════════════════════════════════════════════════════════════════════════════

def render_profile_card(
	*, nick: str, house: str | None, position: str, rank_name: str, rating: int,
	wins: int, losses: int, draws: int, streak: int,
	peak: int | None = None, best_streak: int | None = None, history=(),
	teammate=None, nemesis=None, avatar_bytes: bytes | None = None,
	emblem_bytes: bytes | None = None, career_matches: int = 0,
	footnote: str | None = None, honors=(), font_dir: Path | None = None,
) -> bytes:
	"""Render the card; returns PNG bytes. All stats are ALL-TIME (across
	seasons) except `rating`/`streak`, which are the player's current state.
	`draws` is the ABORT count (Q6 has no draws; the name matches the schema).

	peak:        all-time highest rating (small line under the rank name)
	best_streak: all-time longest win streak (tiny note under STREAK)
	teammate:    (nick, games_together) or None
	nemesis:     (nick, my_wins_vs, my_losses_vs) or None
	history:     chronological rating values (sparkline uses the last 20)
	career_matches: all-time ranked count — picks the painted frame around
	             the avatar: bronze 50 → silver 100 → gold 250 → gold with
	             the Snitch 500 → crowned champion 1000 (none below 50)
	footnote:    bottom-left stamp, e.g. "Since Mar 2026 • 214 ranked matches"
	honors:      season honors in display order, dicts of season, place (1-3 for
	             a medal, None for a champion's gem), icon (the champion role's
	             image bytes) and colour (its RGB); any at all add the shelf
	"""
	font_dir = Path(font_dir) if font_dir else _FONT_DIR
	regular, bold = _fonts(font_dir)
	bg_top, bg_bottom, accent = HOUSE_THEMES.get(house, HOUSE_THEMES[None])
	rank_col = RANK_COLOURS.get(rank_name, accent)
	spark = _spark_coords(history)

	card = _gradient(bg_top, bg_bottom)

	# ── translucent layer: watermark, sparkline panel + fill ──────────────────
	overlay = Image.new('RGBA', (CARD_W, CARD_H), (0, 0, 0, 0))
	odraw = ImageDraw.Draw(overlay)

	# Watermark: the house EMBLEM (the server's custom-emoji art, fetched by
	# the command and passed as bytes) ghosted on the right in its own
	# colours. Falls back to the big house initial (or Q6) when no emblem is
	# available or the bytes don't decode.
	emblem_drawn = False
	if emblem_bytes:
		try:
			em = Image.open(io.BytesIO(emblem_bytes)).convert('RGBA')
			h = 240
			w = max(1, round(em.width * h / em.height))
			em = em.resize((w, h))
			# keep the emblem's colours; soften by scaling its alpha channel.
			# NOTE: paste WITHOUT a mask — the alpha is already in `em`, and
			# passing it again as the mask applies the ghosting twice (0.42²)
			# while premultiplying the colours toward black (the watermark
			# came out invisible). Verbatim paste + the final
			# alpha_composite = one true 42% ghost.
			em.putalpha(em.getchannel('A').point(lambda a: int(a * 0.42)))
			overlay.paste(em, (CARD_W - w - 34, 28))
			emblem_drawn = True
		except Exception:
			emblem_drawn = False
	if not emblem_drawn:
		mark = house[0].upper() if house else 'Q6'
		f_mark = bold(230)
		mw = odraw.textlength(mark, font=f_mark)
		odraw.text((CARD_W - mw - 36, 8), mark, font=f_mark, fill=accent + (26,))

	odraw.rounded_rectangle(SPARK_PANEL, radius=8, outline=(255, 255, 255, 36), width=1)
	if spark:
		x0, _, x1, y1 = SPARK_PANEL
		fill_poly = spark + [(spark[-1][0], y1 - 2), (spark[0][0], y1 - 2)]
		odraw.polygon(fill_poly, fill=accent + (36,))

	card = Image.alpha_composite(card, overlay)
	draw = ImageDraw.Draw(card)

	# ── opaque layer ──────────────────────────────────────────────────────────
	draw.rectangle((0, 0, CARD_W, 6), fill=accent)

	style = regalia_style(career_matches)
	frame = _frame(style) if style else None
	if frame is None:
		_paste_avatar(card, draw, avatar_bytes, nick, accent, bold)
	else:
		_paste_avatar(card, draw, avatar_bytes, nick, accent, bold, radius=FRAMED_AVATAR_R, ring=False)

	# identity
	name = _truncate(draw, nick, bold(42), 380)
	draw.text((190, 58), name, font=bold(42), fill=WHITE)
	subtitle = f"{house} • {position}" if house else position
	draw.text((192, 114), subtitle, font=regular(24), fill=accent)

	# right block: rating / rank / place
	f_rating = bold(54)
	r_text = str(rating)
	draw.text((860 - draw.textlength(r_text, font=f_rating), 40), r_text, font=f_rating, fill=WHITE)
	f_rank = bold(26)
	rank_text = rank_name.upper()
	draw.text((860 - draw.textlength(rank_text, font=f_rank), 104), rank_text, font=f_rank, fill=rank_col)
	if peak:
		p_text = f"Peak {peak}"
		f_peak = regular(16)
		draw.text((860 - draw.textlength(p_text, font=f_peak), 140), p_text, font=f_peak, fill=GREY)

	# stats row
	total = wins + losses
	wr = int(wins * 100 / total) if total else 0
	if streak > 0:
		streak_text, streak_col = f"W{streak}", GREEN
	elif streak < 0:
		streak_text, streak_col = f"L{-streak}", RED
	else:
		streak_text, streak_col = "—", GREY
	stats = [
		("RECORD", f"{wins}-{losses}-{draws}", WHITE),
		("WIN RATE", f"{wr}%", WHITE),
		("STREAK", streak_text, streak_col),
	]
	# Column stops are FIXED so cards align when compared side by side; the
	# RECORD value alone grows with a career ("612-380-12"), so each value
	# steps its font down until it fits the lane instead of spilling into
	# the next column (readability floor: 16).
	stops = (190, 345, 480)
	lane = stops[1] - stops[0] - 16
	for (label, value, col), x in zip(stats, stops):
		draw.text((x, 166), label, font=regular(15), fill=GREY)
		size = 27
		while size > 16 and draw.textlength(value, font=bold(size)) > lane:
			size -= 1
		draw.text((x, 186 + (27 - size)), value, font=bold(size), fill=col)
	if best_streak and best_streak >= 1:
		draw.text((stops[2], 218), f"best W{best_streak}", font=regular(13), fill=GREY)

	# sparkline stroke (fill already composited underneath)
	if spark:
		draw.line(spark, fill=accent, width=2)
		for px, py in (spark[0], spark[-1]):
			draw.ellipse((px - 3, py - 3, px + 3, py + 3), fill=accent)
	else:
		draw.text(
			(SPARK_PANEL[0] + 12, (SPARK_PANEL[1] + SPARK_PANEL[3]) // 2 - 8),
			"no rating history yet", font=regular(14), fill=GREY
		)

	# teammate / nemesis footer
	fx = 590
	draw.text((fx, 176), "MOST TEAMED", font=regular(15), fill=GREY)
	mate = f"{teammate[0]}  ({teammate[1]}x)" if teammate else "—"
	draw.text((fx, 196), _truncate(draw, mate, regular(20), 280), font=regular(20), fill=WHITE)
	draw.text((fx, 232), "NEMESIS", font=regular(15), fill=GREY)
	foe = f"{nemesis[0]}  ({nemesis[1]}-{nemesis[2]})" if nemesis else "—"
	draw.text((fx, 252), _truncate(draw, foe, regular(20), 280), font=regular(20), fill=WHITE)

	# footnote (bottom-left): "Since Mar 2026 • 214 ranked matches"
	if footnote:
		draw.text((16, 280), footnote, font=regular(13), fill=GREY)

	# ── career milestone frame (drawn last, over everything): the avatar sits
	# in its opening, so the frame's ring hides the avatar's edge ──
	if frame is not None:
		half = FRAME_SIZE // 2
		card.alpha_composite(frame, (AVATAR_CENTRE[0] - half, AVATAR_CENTRE[1] - half))

	if honors:
		card = _add_shelf(card, list(honors), accent, bg_bottom, regular, bold)

	buf = io.BytesIO()
	card.convert('RGB').save(buf, format='PNG')
	return buf.getvalue()
