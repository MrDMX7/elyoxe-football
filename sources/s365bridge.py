"""365Scores standing in for FotMob (FotMob has answered 401/403 to every request since 2026-12-01 09:06 UTC: the day list,
the competition pages and the match details all stopped, and the site showed «ما في مباريات في هاليوم»).

The site's ids are FotMob's (match pages /m/<id>/, team and competition files), so nothing here invents an id: a
365Scores game is tied to the fixture we already hold in comp/<id>/fixtures.json (same competition, same teams, kickoff
near), and takes that fixture's ids. What it gives back:

  day(raw, …)        the all-scores day -> FotMob's day-list shape for the games tied to a fixture (so
                     FotMob.day_from_raw and compute/allday.py read it unchanged) + every other game of the day as
                     "365:" leagues for v1/all
  patch_fixtures(…)  status, score and kickoff of the stored fixtures from a competition's games
  standings(…)       the stored table's rows with 365Scores' numbers and order

Competitions: db/scores365.py SITE_COMPS (FotMob id -> 365Scores id). Teams: v1/s365/fmmap.json, which lacks about half
of the site's teams, so a game with one or no known team is tied by the other team and the kickoff, and the pairing it
proves is kept (`learned`, state/s365_teams.json).

  /web/games/allscores/?…&sports=1&startDate=dd/mm/yyyy&endDate=…&onlyMajorGames=false    every football game of a UAE day
  /web/games/?…&competitions=<ids>&startDate=…&endDate=…     a competition's games; a window over 31 days answers empty
  /web/standings/?…&competitions=<id>
  /web/stats/?…&competitions=<id>             the top 20 of each list (goals, assists, goals + assists …)
"""
import re
import unicodedata
from datetime import datetime

from timeutil import parse_utc, iso
from . import s365 as S365
from . import schema as S

NAME = "365scores"
# FotMob competition id -> 365Scores competition id (a copy of db/scores365.py SITE_COMPS: the Lambda carries no db/)
SITE_COMPS = {538: 549, 11027: 6181, 9943: 6346, 11026: 5447, 329: 5452, 290: 6196, 77: 5930, 10242: 7674, 9571: 6332, 525: 623, 9469: 568,
              9470: 8135, 10474: 6840, 78: 5096, 10703: 8268, 536: 649, 9942: 5501, 10074: 6164, 535: 408, 519: 552, 47: 7, 87: 11, 55: 17, 54: 25,
              53: 35, 42: 572, 73: 573, 10216: 7685, 530: 557, 11840: 5420, 516: 560, 544: 554, 9941: 553, 10314: 5595, 524: 6822, 529: 5473,
              10721: 5502, 11018: 6242, 526: 624, 9468: 627, 289: 167, 130: 104, 10043: 7242, 297: 171, 44: 595, 45: 102, 299: 389, 112: 72,
              268: 113, 9806: 7016, 50: 6316, 10609: 5472, 10608: 588, 10195: 5421, 114: 570}
# 365Scores country id -> the code compute/allday.py orders by (Arab countries, the big European leagues, international)
CC = {124: "UAE", 122: "KSA", 115: "QAT", 126: "KUW", 116: "BHR", 117: "OMA", 114: "IRQ", 119: "JOR", 125: "SYR", 123: "LBN",
      226: "PLE", 170: "YEM", 131: "EGY", 130: "SUD", 161: "LBY", 135: "TUN", 139: "ALG", 127: "MAR",
      1: "ENG", 2: "ESP", 3: "ITA", 4: "GER", 5: "FRA", 11: "POR", 7: "NED", 54: "INT", 19: "INT", 171: "INT", 44: "INT", 17: "INT"}
LOWER_AR = re.compile(r"سيدات|للسيدات|نساء|تحت \d\d|شباب|الرديف|ناشئين|أولمبي|الهواة")
PAIR_DAYS = 5          # the same two teams in the same competition this close to the stored kickoff = the same fixture
ONE_TEAM_HOURS = 12
SAME_KICKOFF_MIN = 5


def _dmy(d):
    return d.strftime("%d/%m/%Y")


def all_url(ymd):
    d = _dmy(datetime.strptime(ymd, "%Y%m%d"))
    return f"{S365.BASE}/web/games/allscores/?{S365.Q}&sports=1&startDate={d}&endDate={d}&showOdds=false&onlyMajorGames=false"


def fetch_all(http, ymd):
    return http.get_json(all_url(ymd), headers=S365.HEADERS, min_ttl=20)


def comp_url(comp365, start, end):
    return f"{S365.BASE}/web/games/?{S365.Q}&competitions={comp365}&startDate={_dmy(start)}&endDate={_dmy(end)}"


def fetch_comp(http, comp365, start, end):
    return http.get_json(comp_url(comp365, start, end), headers=S365.HEADERS, min_ttl=60)


def fetch_standings(http, comp365):
    return http.get_json(f"{S365.BASE}/web/standings/?{S365.Q}&competitions={comp365}", headers=S365.HEADERS, min_ttl=60)


def fetch_stats(http, comp365):
    return http.get_json(f"{S365.BASE}/web/stats/?{S365.Q}&competitions={comp365}", headers=S365.HEADERS, min_ttl=600)


LEADER_TABLES = {1: "goals", 3: "assists", 5: "goals_assists"}     # 365Scores' athlete table id -> our list


_FOLD = str.maketrans({"ø": "o", "Ø": "O", "ß": "ss", "æ": "ae", "Æ": "Ae", "đ": "d", "Đ": "D", "ł": "l", "Ł": "L", "ı": "i", "ð": "d", "þ": "th"})


def _tokens(name):
    s = unicodedata.normalize("NFKD", str(name or "").translate(_FOLD)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).split()


def match_player(slug, cands):
    """365Scores' Latin slug (erling-haaland, barry) against one team's players [(FotMob id, Latin name)] -> the id, or
    None unless exactly one fits: the same words, then one name inside the other, then the same last word."""
    st = _tokens(slug)
    if not st:
        return None
    named = [(pid, _tokens(n)) for pid, n in cands]
    for fits in (lambda ct: ct == st, lambda ct: ct and (set(st) <= set(ct) or set(ct) <= set(st)), lambda ct: ct and ct[-1] == st[-1]):
        hit = {pid for pid, ct in named if fits(ct)}
        if len(hit) == 1:
            return hit.pop()
        if hit:
            return None
    return None


def _score(t):
    s = (t or {}).get("score")
    return int(s) if isinstance(s, (int, float)) and s >= 0 else None


def status_block(g):
    """A 365Scores game -> FotMob's status block (sources/fotmob.py status_of reads it back)."""
    st, minute = S365.status(g)
    txt = g.get("statusText") or ""
    b = {"utcTime": iso(parse_utc(g.get("startTime"))), "started": st in ("live", "ht", "finished", "abandoned"),
         "finished": st == "finished", "cancelled": st in ("postponed", "cancelled", "abandoned")}
    if st == "postponed":
        b["reason"] = {"short": "PP"}
    elif st == "abandoned":
        b["reason"] = {"short": "AB"}
    elif st == "cancelled":
        b["reason"] = {"short": "Canc"}
    elif st == "finished":
        b["reason"] = {"short": "Pen" if "ترجيح" in txt else "AET" if "إضافي" in txt or "اضافي" in txt else "FT"}
    elif st == "ht":
        b["liveTime"] = {"short": "HT"}
    elif st == "live":
        b["liveTime"] = {"short": minute or ""}
    h, a = _score(g.get("homeCompetitor")), _score(g.get("awayCompetitor"))
    if h is not None and a is not None and st not in ("scheduled", "postponed", "cancelled"):
        b["scoreStr"] = f"{h} - {a}"
    return b


class Bridge:
    def __init__(self, comp_map, team_map, learned, fixtures, games=None, games_since=None):
        """comp_map {FotMob competition id: 365Scores id}; team_map {FotMob team id: 365Scores team id} (fmmap.json);
        learned {str(365Scores team id): FotMob team id}, filled in here; fixtures(cid) -> the stored fixtures;
        games {str(FotMob match id): [365Scores game id, kickoff, competition]}, filled in by every tie of a match that kicks off
        after games_since (the match detail asks 365Scores by it: sources/s365detail.py)."""
        self.games, self.games_since = games, games_since or ""
        self.comp365 = {int(k): int(v) for k, v in comp_map.items()}
        self.comp_fm = {v: k for k, v in self.comp365.items()}
        self.t = {int(v): int(k) for k, v in (team_map or {}).items()}
        self.learned = learned
        for k, v in learned.items():
            self.t.setdefault(int(k), int(v))
        self.known_fm = set(self.t.values())
        self.fixtures = fixtures

    def team(self, tid365):
        return self.t.get(tid365)

    def _learn(self, tid365, fm_id):
        if tid365 is None or fm_id is None or tid365 in self.t or fm_id in self.known_fm:
            return
        self.t[tid365] = fm_id
        self.known_fm.add(fm_id)
        self.learned[str(tid365)] = fm_id

    def tie(self, cid, games):
        """One competition's 365Scores games -> [(game, fixture)] for the games that are a stored fixture. Surest first:
        both teams known; one team known and the kickoff within half a day; no team known, and the only game and the
        only free fixture at that kickoff."""
        fx = [f for f in self.fixtures(cid) or [] if _key(f) and (f.get("home") or {}).get("id") and (f.get("away") or {}).get("id")]
        used, out, rest = set(), [], []

        def gap(f, ko):
            fk = parse_utc(f.get("kickoff_utc"))
            return abs((fk - ko).total_seconds()) if fk and ko else None

        for g in games:
            ko = parse_utc(g.get("startTime"))
            h, a = self.team((g.get("homeCompetitor") or {}).get("id")), self.team((g.get("awayCompetitor") or {}).get("id"))
            if not (h and a):
                rest.append(g)
                continue
            cand = [(gap(f, ko), f) for f in fx if _key(f) not in used and f["home"]["id"] == h and f["away"]["id"] == a]
            near = [c for c in cand if c[0] is not None and c[0] <= PAIR_DAYS * 86400]
            pick = min(near, key=lambda c: c[0])[1] if near else cand[0][1] if len(cand) == 1 and cand[0][0] is None else None
            if pick:
                used.add(_key(pick))
                out.append((g, pick))
        later = []
        for g in rest:
            ko = parse_utc(g.get("startTime"))
            hc, ac = g.get("homeCompetitor") or {}, g.get("awayCompetitor") or {}
            h, a = self.team(hc.get("id")), self.team(ac.get("id"))
            if not (h or a) or not ko:
                later.append(g)
                continue
            cand = [f for f in fx if _key(f) not in used and (f["home"]["id"] == h if h else f["away"]["id"] == a)
                    and (gap(f, ko) if gap(f, ko) is not None else 1e12) <= ONE_TEAM_HOURS * 3600]
            if len(cand) == 1:
                f = cand[0]
                used.add(_key(f))
                self._learn(hc.get("id"), f["home"]["id"])
                self._learn(ac.get("id"), f["away"]["id"])
                out.append((g, f))
        by_ko = {}
        for g in later:
            by_ko.setdefault(iso(parse_utc(g.get("startTime"))), []).append(g)
        for k, gs in by_ko.items():
            ko = parse_utc(k)
            if len(gs) != 1 or not ko:
                continue
            cand = [f for f in fx if _key(f) not in used and (gap(f, ko) if gap(f, ko) is not None else 1e12) <= SAME_KICKOFF_MIN * 60
                    and f["home"]["id"] not in self.known_fm and f["away"]["id"] not in self.known_fm]
            if len(cand) == 1:
                g, f = gs[0], cand[0]
                used.add(_key(f))
                self._learn((g.get("homeCompetitor") or {}).get("id"), f["home"]["id"])
                self._learn((g.get("awayCompetitor") or {}).get("id"), f["away"]["id"])
                out.append((g, f))
        if self.games is not None:
            for g, f in out:
                if f.get("id") and g.get("id"):
                    row = [g["id"], iso(parse_utc(g.get("startTime"))) or f.get("kickoff_utc"), cid]
                    if (row[1] or "") >= self.games_since and self.games.get(str(f["id"])) != row:
                        self.games[str(f["id"])] = row
        return out

    # ---------- the day ----------
    def day(self, raw, cc_of=lambda cid: None):
        """All-scores payload -> (FotMob-shaped day list of the games tied to a fixture, the other games as "365:" leagues)."""
        raw = raw or {}
        by_comp = {}
        for g in raw.get("games") or []:
            cid = self.comp_fm.get(g.get("competitionId"))
            if cid is not None:
                by_comp.setdefault(cid, []).append(g)
        leagues, tied = [], set()
        for cid, games in by_comp.items():
            ms = []
            for g, f in self.tie(cid, games):
                if not f.get("id"):          # an official fixture FotMob never published: no match page to point at
                    continue
                tied.add(g.get("id"))
                ms.append(fotmob_match(g, f))
            if ms:
                leagues.append({"id": cid, "primaryId": cid, "name": "", "ccode": cc_of(cid) or "", "matches": ms})
        return {"leagues": leagues}, world_leagues(raw, tied)

    # ---------- a competition ----------
    def patch_fixtures(self, cid, raw):
        """The stored fixtures with 365Scores' status, score and kickoff -> (fixtures, the ones that changed)."""
        fx = [dict(f) for f in self.fixtures(cid) or []]
        by_id = {_key(f): f for f in fx if _key(f)}
        changed = []
        for g, f0 in self.tie(cid, (raw or {}).get("games") or []):
            f = by_id[_key(f0)]
            new = match_fields(g)
            if any(f.get(k) != v for k, v in new.items()):
                f.update(new, s365=g.get("id"), source=NAME)
                changed.append(f)
        return fx, changed

    def standings(self, prev, raw, fixtures=None):
        """The stored table (prev: comp/<id>/standings.json) with 365Scores' numbers and order, or None when a team of
        ours has no row there (an unknown pairing: better yesterday's table than a wrong one)."""
        rows365 = {}
        for s in (raw or {}).get("standings") or []:
            for r in s.get("rows") or []:
                fm = self.team((r.get("competitor") or {}).get("id"))
                if fm:
                    rows365.setdefault(fm, []).append(r)
        if not prev or not prev.get("groups"):
            return None
        out = dict(prev, groups=[], source=NAME)
        out.pop("magic", None)
        for g in prev["groups"]:
            rows = []
            for r in g.get("rows") or []:
                cands = rows365.get((r.get("team") or {}).get("id")) or []
                if not cands:
                    return None
                # a team in two tables of one competition (league phase + a group): the row with the nearest games played
                c = min(cands, key=lambda x: (abs((x.get("gamePlayed") or 0) - (r.get("played") or 0)) if len(cands) > 1 else 0))
                gf, ga = int(c.get("for") or 0), int(c.get("against") or 0)
                rows.append((c.get("position") or 999, dict(r, played=int(c.get("gamePlayed") or 0), won=int(c.get("gamesWon") or 0),
                                                           drawn=int(c.get("gamesEven") or 0), lost=int(c.get("gamesLost") or 0),
                                                           gf=gf, ga=ga, gd=gf - ga, pts=int(c.get("points") or 0), live=False)))
            zones = [r.get("zone") for r in g.get("rows") or []]
            rows.sort(key=lambda x: x[0])
            new = []
            for i, (_, r) in enumerate(rows):
                r["rank"] = i + 1
                r["zone"] = zones[i] if i < len(zones) else None
                r.pop("last_season_same_round", None)
                if fixtures is not None and isinstance(r.get("form"), list):
                    r["form"] = form_of((r.get("team") or {}).get("id"), fixtures)
                new.append(r)
            out["groups"].append(dict(g, rows=new))
        return out

    def leaders(self, raw, players, team_ref):
        """365Scores' scorer lists in the shape of comp/<id>/stats.json `lists`. players {FotMob team id: [(FotMob player
        id, Latin name)]} gives a row the player id the site links by; a player it cannot place keeps id None, the name
        from 365Scores' slug and `name_ar`. team_ref(FotMob team id) -> the team as the site stores it. Top 20 only."""
        teams365 = {c.get("id"): c for c in (raw or {}).get("competitors") or []}
        lists = {}
        stats = (raw or {}).get("stats")
        ath = (stats if isinstance(stats, dict) else {}).get("athletesStats")
        for t in (ath if isinstance(ath, dict) else {}).get("tables") or []:
            key = LEADER_TABLES.get(t.get("id"))
            if not key:
                continue
            rows = []
            for r in t.get("rows") or []:
                e = r.get("entity") or {}
                try:
                    value = int(float(((r.get("stats") or [{}])[0]).get("value")))
                except (TypeError, ValueError):
                    continue
                fm = self.team(e.get("competitorId"))
                team = (team_ref(fm) if fm else None) or {"id": fm, "name": (teams365.get(e.get("competitorId")) or {}).get("name"),
                                                          "name_ar": (teams365.get(e.get("competitorId")) or {}).get("name")}
                slug = e.get("nameForURL") or ""
                pid = match_player(slug, players.get(fm) or []) if fm else None
                latin = next((n for i, n in players.get(fm) or [] if i == pid), None) or " ".join(w.capitalize() for w in slug.split("-"))
                rows.append({"player": {"id": pid, "name": latin or e.get("name"), "name_ar": e.get("name")}, "team": team,
                             "value": value, "matches": None, "minutes": None, "s365": e.get("id")})
            rows.sort(key=lambda x: -x["value"])
            for i, x in enumerate(rows):
                x["rank"] = rows[i - 1]["rank"] if i and rows[i - 1]["value"] == x["value"] else i + 1
            if rows:
                lists[key] = [{"rank": x.pop("rank"), **x} for x in rows]
        return lists


def _key(f):
    """A stored fixture's key: FotMob's match id, or uaepl.ae's for the rounds FotMob had not published (id null)."""
    return f.get("id") or f.get("ext_id")


def form_of(tid, fixtures, n=5):
    """A team's last n results in these fixtures, oldest first (the table rows' `form`)."""
    out = []
    for f in sorted((f for f in fixtures if f.get("status") == S.FINISHED and f.get("score") and f.get("kickoff_utc")
                     and tid in ((f.get("home") or {}).get("id"), (f.get("away") or {}).get("id"))), key=lambda f: f["kickoff_utc"]):
        mine, theirs = (f["score"]["home"], f["score"]["away"]) if f["home"]["id"] == tid else (f["score"]["away"], f["score"]["home"])
        if mine is None or theirs is None:
            continue
        out.append("W" if mine > theirs else "L" if mine < theirs else "D")
    return out[-n:] or None


def match_fields(g):
    """The fixture fields a 365Scores game settles, in the normalized schema's words."""
    from .fotmob import status_of, score_of
    from timeutil import kickoff_pair
    b = status_block(g)
    status, detail, minute = status_of(b)
    out = {"status": status, "status_detail": detail, "minute": minute,
           "score": score_of(b.get("scoreStr")) if status not in (S.SCHEDULED, S.POSTPONED, S.CANCELLED) else None}
    ko = parse_utc(g.get("startTime"))
    if ko:
        out.update(kickoff_pair(ko))
    return out


def fotmob_match(g, f):
    """A 365Scores game tied to the stored fixture f -> a match of FotMob's day list (f's ids and names)."""
    h, a = g.get("homeCompetitor") or {}, g.get("awayCompetitor") or {}
    b = status_block(g)
    live = b.get("started") and not b.get("cancelled")
    return {"id": f["id"], "status": b, "tournamentStage": f.get("round") or (str(g["roundNum"]) if g.get("roundNum") else None),
            "s365": g.get("id"),
            "home": {"id": f["home"]["id"], "name": f["home"].get("name"), "score": _score(h) if live else None, "redCards": h.get("redCards")},
            "away": {"id": f["away"]["id"], "name": f["away"].get("name"), "score": _score(a) if live else None, "redCards": a.get("redCards")}}


def world_leagues(raw, skip=()):
    """Every game of the all-scores day that is not one of ours, as v1/all leagues (ids "365:…")."""
    raw = dict(raw or {})
    raw["games"] = [g for g in raw.get("games") or [] if g.get("id") not in skip]
    comps = {c.get("id"): c for c in raw.get("competitions") or []}
    out = S365.leagues(raw, only_cc=None)
    for lg in out:
        c = comps.get(int(lg["id"][len(S365.PREFIX):])) or {}
        lg["cc"] = CC.get(c.get("countryId"), "")
        if LOWER_AR.search(lg.get("name") or ""):
            lg["_lower"] = True
    return out
