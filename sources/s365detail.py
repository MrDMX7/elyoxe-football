"""A 365Scores game as a match detail (match/<id>.json) while FotMob is out of reach: events, line-ups, statistics.

The detail takes the stored fixture's ids (sources/s365bridge.py ties the game to it). Players: 365Scores names them in
Arabic with a Latin slug; the slug is matched against the team's players we already hold (FotMob id, Latin name), so a
matched player keeps his page, his Arabic name from names/players_ar.json and his place in the ledger. One it cannot
place has id None, 365Scores' Arabic name and `s365` (the game's member id; the site pairs events and line-up by it).

Event ids carry the 365Scores member id, never the FotMob id: a player matched on a later pass must not turn a goal
already pushed into a «new» event.

  /web/game/?…&gameId=<id>            the game: events, line-ups, half-time score, venue, referee
  /web/game/stats/?…&games=<id>       team statistics
"""
import re

from . import s365 as S365
from . import schema as S
from .s365bridge import NAME, match_fields, match_player

GAME_TTL = 20
STATS_TTL = 60


def fetch_game(http, gid):
    return http.get_json(f"{S365.BASE}/web/game/?{S365.Q}&gameId={gid}", headers=S365.HEADERS, min_ttl=GAME_TTL)


def fetch_game_stats(http, gid):
    return http.get_json(f"{S365.BASE}/web/game/stats/?{S365.Q}&games={gid}", headers=S365.HEADERS, min_ttl=STATS_TTL)


# 365Scores statistic id -> (group, FotMob's key: the site's Arabic labels and the ledger read the stats by it)
STATS = {10: ("top_stats", "BallPossesion"), 76: ("top_stats", "expected_goals"), 3: ("top_stats", "total_shots"),
         4: ("top_stats", "ShotsOnTarget"), 24: ("top_stats", "big_chance"), 36: ("top_stats", "big_chance_missed_title"),
         19: ("top_stats", "accurate_passes"), 12: ("top_stats", "fouls"), 8: ("top_stats", "corners"),
         5: ("shots", "ShotsOffTarget"), 6: ("shots", "blocked_shots"), 25: ("shots", "shots_woodwork"),
         146: ("shots", "shots_inside_box"), 147: ("shots", "shots_outside_box"),
         79: ("expected_goals", "expected_goals_on_target"),
         21: ("passes", "passes"), 148: ("passes", "own_half_passes"), 149: ("passes", "opposition_half_passes"),
         53: ("passes", "long_balls_accurate"), 52: ("passes", "accurate_crosses"), 15: ("passes", "player_throws"),
         9: ("passes", "Offsides"),
         51: ("defence", "matchstats.headers.tackles"), 41: ("defence", "interceptions"), 40: ("defence", "clearances"),
         23: ("defence", "keeper_saves"),
         150: ("duels", "duel_won"), 55: ("duels", "ground_duels_won"), 56: ("duels", "aerials_won"), 54: ("duels", "dribbles_succeeded"),
         1: ("discipline", "yellow_cards"), 2: ("discipline", "red_cards")}
GROUPS = ("top_stats", "shots", "expected_goals", "passes", "defence", "duels", "discipline")
ROLE = {1: "GK", 2: "DF", 3: "MF", 4: "FW"}
STARTING, SUBSTITUTE, MISSING, MANAGEMENT = 1, 2, 3, 4
EV_GOAL, EV_YELLOW, EV_RED, EV_MISSED_PEN, EV_SUB = 1, 2, 3, 6, 1000
SUB_OWN, SUB_PEN = 2, 3
HALF_TIME_STAGE = 7
ARABIC = re.compile(r"[؀-ۿ]")


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _latin(slug):
    return " ".join(w.capitalize() for w in str(slug or "").split("-") if w)


def _value(v):
    """'20%' -> 20, '1.37' -> 1.37, '11' -> 11, '13/63 (21%)' -> '13 (21%)' (FotMob's «count (rate)»)."""
    s = str(v if v is not None else "").strip()
    m = re.fullmatch(r"(\d+)\s*/\s*\d+\s*\((\d+)%\)", s)
    if m:
        return f"{m.group(1)} ({m.group(2)}%)"
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)%?", s)
    if m:
        f = float(m.group(1))
        return int(f) if f == int(f) and "." not in m.group(1) else f
    return s or None


def stats(raw, home365):
    """/web/game/stats -> the detail's stats groups [{key, title, items [{key, title, home, away}]}]."""
    by = {}
    for s in (raw or {}).get("statistics") or []:
        if s.get("id") in STATS:
            by.setdefault(s["id"], {})["home" if s.get("competitorId") == home365 else "away"] = _value(s.get("value"))
    tot = by.get(21) or {}
    acc = by.get(19)
    if acc:
        for side in ("home", "away"):       # FotMob prints accurate passes as «98 (57%)»
            a, t = acc.get(side), tot.get(side)
            if isinstance(a, int) and isinstance(t, int) and t:
                acc[side] = f"{a} ({round(a * 100 / t)}%)"
    groups = {}
    for sid, (grp, key) in STATS.items():
        v = by.get(sid)
        if v and v.get("home") is not None and v.get("away") is not None:
            groups.setdefault(grp, []).append({"key": key, "title": key, "home": v["home"], "away": v["away"]})
    return [{"key": g, "title": g, "items": groups[g]} for g in GROUPS if groups.get(g)]


def _xg(groups):
    for g in groups:
        for it in g["items"]:
            if it["key"] == "expected_goals" and isinstance(it["home"], (int, float)) and isinstance(it["away"], (int, float)):
                return {"home": it["home"], "away": it["away"]}
    return None


class _People:
    """The game's members -> the player as the detail carries him."""

    def __init__(self, g, home365, players):
        self.mem = {m["id"]: m for m in g.get("members") or [] if m.get("id")}
        self.home365 = home365
        self.players = players or {}
        self.memo = {}

    def side(self, competitor):
        return "home" if competitor == self.home365 else "away"

    def ref(self, mid365, side=None):
        if mid365 is None:
            return None
        if mid365 in self.memo:
            return dict(self.memo[mid365])
        m = self.mem.get(mid365) or {}
        side = self.side(m["competitorId"]) if m.get("competitorId") else side
        cands = self.players.get(side) or []
        slug = m.get("nameForURL") or ""
        pid = match_player(slug, cands) if slug else None
        name = next((n for i, n in cands if i == pid), None) or _latin(slug) or m.get("name")
        if not name:
            return None
        out = {"id": pid, "name": name, "s365": mid365}
        if m.get("name") and ARABIC.search(m["name"]):
            out["name_ar"] = m["name"]
        self.memo[mid365] = out
        return dict(out)


def events(g, mid, people):
    out, score, seen = [], {"home": 0, "away": 0}, {}
    for e in sorted(g.get("events") or [], key=lambda e: (float(e.get("gameTime") or 0), float(e.get("addedTime") or 0), e.get("order") or 0)):
        et = e.get("eventType") or {}
        kind, sub, sub_name = et.get("id"), et.get("subTypeId"), (et.get("subTypeName") or "").lower()
        if kind not in (EV_GOAL, EV_YELLOW, EV_RED, EV_MISSED_PEN, EV_SUB):
            continue
        side = people.side(e.get("competitorId"))
        extra = (e.get("extraPlayers") or [None])[0]
        minute, added = _int(e.get("gameTime")) or 0, _int(e.get("addedTime")) or None
        ev = {"minute": minute, "added": added, "team": side, "team_id": None, "player": people.ref(e.get("playerId"), side),
              "assist": None, "player_out": None, "score": None, "detail": None}
        if kind == EV_GOAL:      # the competitor is the side the goal counts for, an own goal too
            own = sub == SUB_OWN or "own" in sub_name or "ذاتي" in sub_name or "عكسي" in sub_name
            typ = "own_goal" if own else "penalty_goal" if sub == SUB_PEN or "penalty" in sub_name or "جزاء" in sub_name else "goal"
            score[side] += 1
            ev["score"] = dict(score)
            if typ == "goal":
                ev["assist"] = people.ref(extra, side)
        elif kind == EV_SUB:     # playerId comes on, the extra player goes off
            typ = "sub"
            ev["player_out"] = people.ref(extra, side)
        elif kind == EV_MISSED_PEN:
            typ = "missed_penalty"
        elif kind == EV_RED:
            typ = "second_yellow" if "second" in sub_name or "ثاني" in sub_name else "red"
        else:
            typ = "yellow"
        ev["type"] = typ
        eid = f"{mid}-{typ}-{minute}-{added or 0}-s{e.get('playerId') or 0}"
        seen[eid] = seen.get(eid, 0) + 1
        ev["event_id"] = eid if seen[eid] == 1 else f"{eid}-{seen[eid]}"
        out.append(ev)
    return out


def lineups(g, people, started):
    """Both sides' line-ups, or None until 365Scores has a confirmed eleven for each (a predicted one is not shown as
    the line-up before kickoff)."""
    out = {"type": "lineup"}
    for side, key in (("home", "homeCompetitor"), ("away", "awayCompetitor")):
        lu = (g.get(key) or {}).get("lineups") or {}
        mem = lu.get("members") or []
        if len([m for m in mem if m.get("status") == STARTING]) < 11 or (not started and "مؤكد" not in (lu.get("status") or "")):
            return None
        off = {(m.get("substitution") or {}).get("playerId"): _int((m.get("substitution") or {}).get("time"))
               for m in mem if m.get("substitution")}
        starters, subs, missing, coach = [], [], [], None
        for m in mem:
            p = people.ref(m.get("id"), side)
            if not p:
                continue
            info = people.mem.get(m.get("id")) or {}
            if m.get("status") == MANAGEMENT:
                coach = coach or {"id": None, "name": p["name"], **({"name_ar": p["name_ar"]} if p.get("name_ar") else {})}
                continue
            if m.get("status") == MISSING:
                inj = m.get("injury") or {}
                missing.append({**p, "type": "suspension" if "إيقاف" in (inj.get("reason") or "") or "موقوف" in (inj.get("reason") or "") else "injury",
                                "expected_return": inj.get("expectedReturn")})
                continue
            if m.get("status") not in (STARTING, SUBSTITUTE):
                continue
            yf = m.get("yardFormation") or {}
            first = m.get("status") == STARTING
            xy = None
            if first and yf.get("fieldLine") is not None and yf.get("fieldSide") is not None:
                # 365Scores: line 0 (own goal) to 100, side 0 to 100 -> the 0-1 fractions the pitch view draws (keeper at 0.1)
                xy = {"x": round(yf["fieldSide"] / 100, 3), "y": round(0.1 + yf["fieldLine"] / 100 * 0.77, 3)}
            row = {**p, "number": info.get("jerseyNumber"), "position_id": None, "role": ROLE.get((m.get("position") or {}).get("id")),
                   "country": None, "captain": False, "age": None,
                   "rating": m.get("ranking") if isinstance(m.get("ranking"), (int, float)) and m["ranking"] > 0 else None,
                   "minutes_on": None if first else _int((m.get("substitution") or {}).get("time")),
                   "minutes_off": off.get(m.get("id")), "xy": xy, "xy_h": None}
            (starters if first else subs).append(row)
        out[side] = {"team_id": None, "formation": lu.get("formation"), "coach": coach, "starters": starters, "subs": subs,
                     "unavailable": missing}
    return out


def detail(game, stats_raw, fixture, players=None):
    """(the /web/game payload, the /web/game/stats payload or None, the stored fixture, {"home"|"away": [(FotMob player
    id, Latin name)]}) -> the normalized match detail, with the fixture's ids."""
    g = (game or {}).get("game") or game or {}
    hc, ac = g.get("homeCompetitor") or {}, g.get("awayCompetitor") or {}
    if not g.get("id") or not hc.get("id") or not ac.get("id"):
        raise S.Invalid("365Scores game without competitors")
    mid = fixture["id"]
    d = {k: v for k, v in fixture.items() if k not in ("s365", "source")}
    d.update(match_fields(g), source=NAME, s365=g["id"])
    started = d["status"] in S.LIVE_STATUSES or d["status"] == S.FINISHED
    people = _People(g, hc["id"], players)
    d["events"] = events(g, mid, people) if started else []
    for e in d["events"]:
        e["team_id"] = d[e["team"]]["id"]
    ht = next((s for s in g.get("stages") or [] if s.get("id") == HALF_TIME_STAGE and s.get("isEnded")), None)
    d["halftime_score"] = ({"home": _int(ht.get("homeCompetitorScore")), "away": _int(ht.get("awayCompetitorScore"))}
                           if ht and _int(ht.get("homeCompetitorScore")) is not None and _int(ht.get("homeCompetitorScore")) >= 0 else None)
    d["lineups"] = lineups(g, people, started)
    for side in ("home", "away"):
        if d["lineups"]:
            d["lineups"][side]["team_id"] = d[side]["id"]
    d["stats"] = stats(stats_raw, hc["id"]) if started else []
    d["xg"] = _xg(d["stats"])
    ref = next((o for o in g.get("officials") or [] if o.get("name")), None)
    d["referee"] = ({"id": None, "name": _latin(ref.get("nameForURL")) if ARABIC.search(ref["name"]) and ref.get("nameForURL") else ref["name"],
                     "country": None, "source_stats": None} if ref else None)
    att = (g.get("venue") or {}).get("attendance")
    d["attendance"] = att if isinstance(att, int) and att > 0 and started else None
    d.update(group_id=fixture.get("group_id"), periods={}, venue=None, coverage=None, shotmap=None, momentum=None, highlights=None,
             h2h=None, weather_source=None)
    return d
