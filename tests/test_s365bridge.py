"""sources/s365bridge.py and the poller's fallback to it: the site keeps running from 365Scores while FotMob refuses
every request (since 2026-12-01). Capture: 365Scores' all-scores day of 2026-12-19 (trimmed to 10 games), the stored
Premier League fixtures around it and the team pairs of v1/s365/fmmap.json."""
import copy
import json
from datetime import datetime, timezone

import pytest

from sources import schema as S
from sources import s365bridge as B
from sources.http import FetchError

NOW = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def cap(fx):
    return fx("s365_all_20261219.json")


def _bridge(cap, team_map=None, learned=None, fixtures=None):
    fixtures = cap["fixtures47"] if fixtures is None else fixtures
    return B.Bridge({47: 7}, cap["fmmap"] if team_map is None else team_map, {} if learned is None else learned,
                    lambda cid: fixtures if cid == 47 else [])


def _game(cap, gid):
    return copy.deepcopy(next(g for g in cap["all"]["games"] if g["id"] == gid))


def test_status_block_reads_back_as_our_statuses(cap):
    got = {g["id"]: B.match_fields(g) for g in cap["all"]["games"]}
    assert got[4745958]["status"] == S.FINISHED and got[4745958]["score"] == {"home": 2, "away": 0}
    assert got[4739516]["status"] == S.FINISHED                       # «انتهت للتو»
    assert got[4846853]["status"] == S.POSTPONED and got[4846853]["score"] is None
    assert got[4739517]["status"] in S.LIVE_STATUSES and got[4739517]["score"] == {"home": 0, "away": 0}
    assert got[4784481]["status"] == S.SCHEDULED and got[4784481]["score"] is None
    assert got[4741949]["kickoff_utc"] == "2026-12-19T12:30:00Z"


def test_day_gives_our_matches_fotmob_ids_and_keeps_the_rest_as_world(cap):
    raw, world = _bridge(cap).day(cap["all"])
    assert [lg["id"] for lg in raw["leagues"]] == [47]
    assert sorted(m["id"] for m in raw["leagues"][0]["matches"]) == [5795565, 5795567, 5795570, 5795571, 5795572]
    m = next(m for m in raw["leagues"][0]["matches"] if m["id"] == 5795567)
    assert (m["home"]["id"], m["away"]["id"], m["tournamentStage"]) == (9937, 10261, "16")
    ids = [g["id"] for lg in world for g in lg["matches"]]
    assert len(ids) == 5 and all(lg["id"].startswith("365:") for lg in world)


def test_tie_learns_a_team_from_the_other_side_and_from_a_lone_kickoff(cap):
    tm = {k: v for k, v in cap["fmmap"].items() if k not in ("9937", "8650", "8586")}
    learned = {}
    br = _bridge(cap, tm, learned)
    pairs = {f["id"]: g["id"] for g, f in br.tie(47, [g for g in cap["all"]["games"] if g["competitionId"] == 7])}
    # Brentford unknown: tied by Newcastle + kickoff; Villa–Man United both unknown: the only game at 17:30 UTC
    assert pairs == {5795567: 4741949, 5795572: 4741944, 5795570: 4741946, 5795565: 4741951, 5795571: 4741945}
    assert learned == {"63": 9937, "108": 8650, "114": 8586}


def test_tie_never_gives_one_fixture_to_two_games_nor_crosses_a_season(cap):
    g1, g2 = _game(cap, 4741949), _game(cap, 4741949)
    g2["id"] = 1
    far = _game(cap, 4741944)
    far["startTime"] = "2027-03-01T19:00:00+04:00"                     # the return leg, months away
    assert [(g["id"], f["id"]) for g, f in _bridge(cap).tie(47, [g1, g2, far])] == [(4741949, 5795567)]


def test_patch_fixtures_changes_only_what_365_settles(cap):
    g = _game(cap, 4741949)
    g.update(statusGroup=4, statusText="انتهت", gameTimeDisplay="")
    g["homeCompetitor"]["score"], g["awayCompetitor"]["score"] = 2.0, 1.0
    moved = _game(cap, 4741945)
    moved["startTime"] = "2026-12-20T21:30:00+04:00"
    fx, changed = _bridge(cap).patch_fixtures(47, {"games": [g, moved, _game(cap, 4741944)]})
    assert sorted(f["id"] for f in changed) == [5795567, 5795571] and len(fx) == len(cap["fixtures47"])
    by = {f["id"]: f for f in fx}
    assert by[5795567]["status"] == S.FINISHED and by[5795567]["score"] == {"home": 2, "away": 1} and by[5795567]["round"] == "16"
    assert by[5795571]["kickoff_utc"] == "2026-12-20T17:30:00Z" and by[5795571]["source"] == B.NAME
    assert by[5795572] == next(f for f in cap["fixtures47"] if f["id"] == 5795572)     # nothing new: untouched
    assert cap["fixtures47"][10]["status"] == S.SCHEDULED                # the stored list is not written in place


def test_patch_fixtures_reaches_fixtures_fotmob_never_published(cap):
    fx0 = copy.deepcopy(cap["fixtures47"])
    f = next(f for f in fx0 if f["id"] == 5795567)
    f.update(id=None, ext_id="uaepl:77")
    g = _game(cap, 4741949)
    g.update(statusGroup=4, statusText="انتهت")
    g["homeCompetitor"]["score"], g["awayCompetitor"]["score"] = 1.0, 0.0
    br = _bridge(cap, fixtures=fx0)
    _, changed = br.patch_fixtures(47, {"games": [g]})
    assert [c["ext_id"] for c in changed] == ["uaepl:77"] and changed[0]["status"] == S.FINISHED
    raw, world = br.day({"games": [g], "competitions": cap["all"]["competitions"], "countries": cap["all"]["countries"]})
    assert raw["leagues"] == [] and sum(len(lg["matches"]) for lg in world) == 1     # no match page: stays in the world list


def _table(cap):
    ids = [9937, 10261, 8456]
    prev = {"comp": 47, "magic": {"x": 1}, "source": "fotmob", "groups": [{"name": None, "rows": [
        {"rank": i + 1, "team": {"id": t, "name": str(t)}, "played": 15, "won": 5, "drawn": 5, "lost": 5, "gf": 20, "ga": 20, "gd": 0,
         "pts": 20, "form": ["W"], "zone": z, "live": False, "last_season_same_round": 3}
        for i, (t, z) in enumerate(zip(ids, ("cl", None, "rel")))]}]}
    raw = {"standings": [{"rows": [
        {"competitor": {"id": 116}, "position": 1, "gamePlayed": 16, "gamesWon": 10, "gamesEven": 3, "gamesLost": 3, "for": 30, "against": 12, "points": 33},
        {"competitor": {"id": 110}, "position": 2, "gamePlayed": 16, "gamesWon": 9, "gamesEven": 3, "gamesLost": 4, "for": 25, "against": 15, "points": 30},
        {"competitor": {"id": 63}, "position": 3, "gamePlayed": 16, "gamesWon": 5, "gamesEven": 5, "gamesLost": 6, "for": 20, "against": 22, "points": 20}]}]}
    return prev, raw


def test_standings_take_365_numbers_and_keep_our_rows(cap):
    prev, raw = _table(cap)
    done = [{"id": 1, "status": S.FINISHED, "kickoff_utc": "2026-12-19T12:30:00Z", "home": {"id": 9937}, "away": {"id": 10261},
             "score": {"home": 0, "away": 2}}]
    st = _bridge(cap).standings(prev, raw, done)
    rows = st["groups"][0]["rows"]
    assert [(r["team"]["id"], r["rank"], r["pts"], r["gd"], r["zone"]) for r in rows] == \
        [(10261, 1, 33, 18, "cl"), (8456, 2, 30, 10, None), (9937, 3, 20, -2, "rel")]      # zones stay with the rank
    assert rows[0]["form"] == ["W"] and rows[2]["form"] == ["L"] and rows[1]["form"] is None
    assert st["source"] == B.NAME and "magic" not in st and "last_season_same_round" not in rows[0]
    assert prev["groups"][0]["rows"][0]["pts"] == 20


def test_standings_refuse_a_table_with_a_team_365_does_not_have(cap):
    prev, raw = _table(cap)
    raw["standings"][0]["rows"].pop()
    assert _bridge(cap).standings(prev, raw) is None


def test_form_of_is_the_last_five_oldest_first():
    fx = [{"status": S.FINISHED, "kickoff_utc": f"2026-12-{d:02d}T12:00:00Z", "home": {"id": 1}, "away": {"id": 2},
           "score": {"home": h, "away": a}} for d, (h, a) in enumerate([(1, 0), (0, 0), (0, 1), (2, 0), (3, 3), (1, 0)], 1)]
    assert B.form_of(1, fx) == ["D", "L", "W", "D", "W"] and B.form_of(2, fx) == ["D", "W", "L", "D", "L"]
    assert B.form_of(3, fx) is None


# ---------------------------------------------------------------- the poller
def _poller(tmp_path, cap, monkeypatch, now=NOW):
    import poller as P
    from store import Store, LocalBackend
    p = P.Poller(Store(LocalBackend(tmp_path)))
    p.load()
    p.now_fn = lambda: now
    monkeypatch.setitem(P._FMMAP, "map", None)
    p.store.put_json("s365/fmmap.json", {"map": cap["fmmap"]}, cache="warm")
    p.store.put_json("comp/47/fixtures.json", {"comp": 47, "season": "2026/2027", "matches": cap["fixtures47"]}, cache="warm")
    return p


def _refused(calls):
    def day_raw(ymd):
        calls.append(ymd)
        raise FetchError("https://www.fotmob.com/api/data/matches", "HTTP 403", 403)
    return day_raw


def test_poller_day_comes_from_365_when_fotmob_refuses(tmp_path, cap, monkeypatch):
    p = _poller(tmp_path, cap, monkeypatch)
    calls, day365 = [], copy.deepcopy(cap["all"])
    p.fm.day_raw = _refused(calls)
    monkeypatch.setattr(B, "fetch_all", lambda http, ymd: copy.deepcopy(day365))
    out = p.day_file("20261219", "hot")
    assert sorted(m["id"] for m in out) == [5795565, 5795567, 5795570, 5795571, 5795572]
    doc = p.store.get_json("day/20261219.json")
    assert doc["source"] == B.NAME and len(doc["matches"]) == 5
    m = next(m for m in doc["matches"] if m["id"] == 5795567)
    assert (m["comp"], m["round"], m["status"], m["kickoff_utc"]) == (47, "16", S.SCHEDULED, "2026-12-19T12:30:00Z")
    allday = p.store.get_json("all/20261219.json")
    assert allday["sources"] == [B.NAME] and allday["n"] == 10
    assert p.fm_down() and p.store.health["fotmob:day"]["ok"] is False and p.store.health["s365:all"]["ok"]
    page = p.store.get_json("match/5795567.json")
    assert page["minimal"] and page["events"] == [] and page["home"]["id"] == 9937
    assert p.fetch_detail(5795567, "test") is None                        # no request while FotMob is out

    # the same minute again: FotMob is not asked (the probe is not due), nothing is rewritten
    stamp = page["generated"]
    p.day_file("20261219", "hot")
    assert calls == ["20261219"] and p.store.get_json("match/5795567.json")["generated"] == stamp

    # full time on 365Scores: the day file and the match page follow
    g = next(g for g in day365["games"] if g["id"] == 4741949)
    g.update(statusGroup=4, statusText="انتهت", gameTimeDisplay="")
    g["homeCompetitor"]["score"], g["awayCompetitor"]["score"] = 2.0, 1.0
    p.day_file("20261219", "hot")
    m = next(m for m in p.store.get_json("day/20261219.json")["matches"] if m["id"] == 5795567)
    assert m["status"] == S.FINISHED and m["score"] == {"home": 2, "away": 1}
    page = p.store.get_json("match/5795567.json")
    assert page["status"] == S.FINISHED and page["score"] == {"home": 2, "away": 1} and page["summary_source"] == B.NAME


def test_poller_goes_back_to_fotmob_when_it_answers(tmp_path, cap, monkeypatch, fx):
    from datetime import timedelta
    p = _poller(tmp_path, cap, monkeypatch)
    calls = []
    p.fm.day_raw = _refused(calls)
    monkeypatch.setattr(B, "fetch_all", lambda http, ymd: copy.deepcopy(cap["all"]))
    p.day_file("20261219", "hot")
    assert p.fm_down()
    later = NOW + timedelta(minutes=11)
    p.now_fn = lambda: later
    day = fx("fotmob_day_all_20260930.json")
    p.fm.day_raw = lambda ymd: calls.append(ymd) or json.loads(json.dumps(day))
    p.day_file("20261219", "hot")
    assert len(calls) == 2 and not p.fm_down()
    assert p.store.get_json("day/20261219.json")["source"] == p.fm.name


def test_poller_competition_comes_from_365(tmp_path, cap, monkeypatch):
    p = _poller(tmp_path, cap, monkeypatch)
    p.st["fm_down"] = {"since": "2026-12-01T09:06:00Z"}
    g = _game(cap, 4741949)
    g.update(statusGroup=4, statusText="انتهت", gameTimeDisplay="")
    g["homeCompetitor"]["score"], g["awayCompetitor"]["score"] = 2.0, 1.0
    asked = []
    monkeypatch.setattr(B, "fetch_comp", lambda http, c365, a, b: asked.append(c365) or {"games": [g]})
    monkeypatch.setattr(B, "fetch_standings", lambda http, c365: {"standings": []})
    monkeypatch.setattr(B, "fetch_stats", lambda http, c365: {})
    p.fm.league_raw = lambda *a, **k: 1 / 0                              # never asked while FotMob is out
    comp = next(c for c in p.comps if c["id"] == 47)
    p.refresh_comp(comp)
    assert asked == [7, 7]
    doc = p.store.get_json("comp/47/fixtures.json")
    f = next(f for f in doc["matches"] if f["id"] == 5795567)
    assert f["status"] == S.FINISHED and f["score"] == {"home": 2, "away": 1} and len(doc["matches"]) == len(cap["fixtures47"])
    assert p.store.get_json("match/5795567.json")["status"] == S.FINISHED
    assert p.store.health["comp:47:365"]["ok"]


def test_match_player_wants_one_clear_name():
    squad = [(1, "Erling Haaland"), (2, "Martin Ødegaard"), (3, "Pascal Groß"), (4, "Gabriel Jesus"), (5, "Gabriel Martinelli")]
    assert B.match_player("erling-haaland", squad) == 1
    assert B.match_player("martin-odegaard", squad) == 2                  # ø is no NFKD pair
    assert B.match_player("pascal-gross", squad) == 3
    assert B.match_player("haaland", squad) == 1                          # one name inside the other
    assert B.match_player("gabriel", squad) is None                       # two players fit: nobody
    assert B.match_player("someone-else", squad) is None and B.match_player("", squad) is None


def _stats365(rows, table=1):
    return {"competitors": [{"id": 110, "name": "مانشستر سيتي"}],
            "stats": {"athletesStats": {"tables": [{"id": table, "rows": [
                {"entity": {"id": 900 + i, "name": ar, "nameForURL": slug, "competitorId": 110}, "stats": [{"value": str(v)}]}
                for i, (ar, slug, v) in enumerate(rows)]}]}}}


def test_leaders_take_our_player_ids_and_keep_the_unknown_by_name(cap):
    b = _bridge(cap, team_map={"8456": 110})
    raw = _stats365([("إيرلينغ هالاند", "erling-haaland", 13), ("لاعب يديد", "new-player", 4), ("فيل فودين", "phil-foden", 4)])
    lists = b.leaders(raw, {8456: [(737066, "Erling Haaland"), (815006, "Phil Foden")]}, {8456: {"id": 8456, "name": "Manchester City"}}.get)
    g = lists["goals"]
    assert [(r["rank"], r["player"]["id"], r["value"]) for r in g] == [(1, 737066, 13), (2, None, 4), (2, 815006, 4)]
    assert g[0]["player"]["name"] == "Erling Haaland" and g[0]["team"] == {"id": 8456, "name": "Manchester City"}
    assert g[1]["player"] == {"id": None, "name": "New Player", "name_ar": "لاعب يديد"}
    assert b.leaders({"stats": []}, {}, {}.get) == {} and b.leaders({"stats": {"athletesStats": []}}, {}, {}.get) == {}


def test_poller_scorers_come_from_365_only_when_they_moved(tmp_path, cap, monkeypatch):
    p = _poller(tmp_path, cap, monkeypatch)
    p.store.put_json("s365/fmmap.json", {"map": {**cap["fmmap"], "8456": 110}}, cache="warm")
    old = {"comp": 47, "season": "2026/2027", "source": "fotmob", "lists": {"goals": [
        {"rank": 1, "player": {"id": 737066, "name": "Erling Haaland"}, "team": {"id": 8456, "name": "Manchester City"}, "value": 12},
        {"rank": 2, "player": {"id": 815006, "name": "Phil Foden"}, "team": {"id": 8456, "name": "Manchester City"}, "value": 4}]}}
    p.store.put_json("comp/47/stats.json", old, cache="warm")
    answer = [_stats365([("إيرلينغ هالاند", "erling-haaland", 12), ("فيل فودين", "phil-foden", 4)])]
    monkeypatch.setattr(B, "fetch_stats", lambda http, c365: answer[0])
    assert p.leaders_from_365(47, 7, "2026/2027", None) is None           # the same numbers: the stored list is the fuller one
    assert p.leaders_from_365(47, 7, "2026/2027", None) is None           # and not asked again for two hours
    p.st["s365_leaders_at"].clear()
    answer[0] = _stats365([("إيرلينغ هالاند", "erling-haaland", 13), ("فيل فودين", "phil-foden", 4)])
    doc = p.leaders_from_365(47, 7, "2026/2027", None)
    assert doc["source"] == "365scores" and [(r["player"]["id"], r["value"]) for r in doc["lists"]["goals"]] == [(737066, 13), (815006, 4)]
    p.st["s365_leaders_at"].clear()
    answer[0] = _stats365([("إيرلينغ هالاند", "erling-haaland", 9)])
    assert p.leaders_from_365(47, 7, "2026/2027", None) is None           # behind the stored leader: an older answer


def test_no_back_mail_while_the_site_runs_from_365(tmp_path, cap, monkeypatch):
    p = _poller(tmp_path, cap, monkeypatch)
    p.st["fm_down"] = {"since": "2026-12-01T09:06:00Z"}
    sent = []
    monkeypatch.setattr(p, "_alert", lambda *a, **k: sent.append(a))
    p.source_watch()
    assert not sent and p.st["source_watch"]["first_bad_at"] == "2026-12-01T09:06:00Z" and not p.store.health["source:fotmob"]["ok"]
