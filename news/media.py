"""Official videos for Tifo's matches (owner 2026-09-30: «أول ما يتوفر فيديو رسمي سواء يوتيوب او سوشال ميديا فيه القول ينرفق
عدال للهدف اضغط لمشاهدته، ونفس الشي ملخص المباراة للمباريات»).

  python -m news.media [--local DIR] [--dry] [--explain [MATCH_ID]]      # also a step of news.run (every 15 min on the Fold)

For every match of our competitions that is live or finished in the last 48 h, it looks for the official highlights and a
clip per goal in what the official channels published after kickoff: the YouTube channels of news/sources.yaml (`youtube:`,
read for the journal anyway, and `media:`, read only here), the official X accounts the laptop's reader follows (posts that
carry a video), and FotMob's own highlights link in the match file. Every check has to agree before a video is attached: a
missing video costs nothing, a wrong one costs the page.

A highlights video names both teams (any language, clitics read through, «🇯🇴 🆚 🇸🇾»), says it is a summary (ملخص، أهداف
المباراة, highlights, resumen, sintesi, résumé, Zusammenfassung…), came out after the final whistle (or at half-time), is not
live, a full replay, a preview, a press conference, a women's or youth match, another sport, a game simulation or an old match
(any year, season or date in it must be this match's), and any score in it happened in this match. A goal clip names the
scorer (Latin or Arabic, full name or a surname no teammate or opponent shares) — or says which side scored when that side
had one goal so far («GOAL FOR PERU!») — says it is a goal (or a shot that went in), came out after that goal was scored,
is tied to the match (a team named, the club's or federation's own channel, or the competition's channel), and its score,
minute, penalty, own-goal, equaliser and «second goal» words agree with the event. Two goals by one player are told apart
by those, or by when the clip came out; otherwise the clip is left out. During a live match a clip waits for a match file
read 10 minutes after it came out, so the goal it shows is already in the file.

Published (public, v1/):
  media/<matchId>.json   {generated, match, highlights: [video], goals: {"<minute as shown, 45+2>-<playerId>": [video]}}
                         video = {id, url, title, source (youtube|x), channel, published, image, embed, vertical, lang, conf,
                         found_by (tifo|fotmob), kind (highlights only: summary|goals)}
  media/recent.json      {generated, matches: [{id, comp, kickoff_utc, status, score, home, away, highlights, goals}]}
State (private): state/news/media.json — videos seen (4 days), the match files already read, what each media file holds,
the embed checks. state/news/media-extra.json — what news/media_backfill.py found (videos older than the feeds hold): merged
into every media file this writes."""
import argparse, concurrent.futures as CF, hashlib, itertools, json, os, re, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from news import readers as RD
from news.entities import norm, ar_variants, LATIN_STOP, AR_STOP

STATE = "news/media.json"
EXTRA = "news/media-extra.json"   # news/media_backfill.py: {"matches": {id: {"highlights": [card], "goals": {key: [card]}}}}
# the names official posts gave scorers we know by another name (learn()): {player id: {name: {"n", "chs", "posts", "match",
# "goal", "at"}}}; load_names() adds them, the graph folds them in (docs/2026-11-19-player-aliases.md)
LEARNED = "news/media-learned-aliases.json"
# the Tifo graph's Arabic names per player (graph/, owner 2026-11-19: «نسوي للاعبين أسامي aliases»): {"players": {FotMob player
# id: [name, ...]}} or that map alone; read when it exists (docs/2026-11-19-player-aliases.md)
PLAYER_ALIASES = "graph/player_aliases_ar.json.gz"
WINDOW_H = 48                # a match is followed this long after kickoff (live polling on the site, goal clips)
FOLLOW_H = 7 * 24             # ... and its highlights this long (late extended highlights)
KEEP_VIDEOS_H = 96            # videos are kept this long (the matching runs again on them every run)
LIVE = {"live", "ht"}
DONE = {"finished", "awarded"}
NATIONAL_EXTRA = {329, 77, 10242, 11156}      # national-team competitions whose scope is not "national"
UTC = timezone.utc


def now():
    return datetime.now(UTC)


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def ptime(s):
    if not s:
        return None
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=UTC)).astimezone(UTC)


# ------------------------------------------------------------------------------------------------ text
AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
BIDI = re.compile("[​-‏‪-‮⁦-⁩﻿]")
PARTICLES = {"de", "del", "della", "di", "da", "do", "dos", "das", "du", "des", "of", "the", "von", "van", "der", "den", "y", "e"}


def prep(s):
    """Raw title -> text for norm(): Western digits, no bidi marks, hashtags split («#AtletiRealMadrid» -> «Atleti Real Madrid»,
    «#السعودية_العراق» -> «السعودية العراق»), possessives dropped («Kane's» -> «Kane»)."""
    s = unicodedata.normalize("NFKC", BIDI.sub("", (s or "").translate(AR_DIGITS))).replace("’", "'").replace("`", "'")   # 𝗠𝗔𝗧𝗖𝗛 -> MATCH
    s = re.sub(r"#(\w+)", lambda m: " " + re.sub(r"(?<=[a-z])(?=[A-Z])|_", " ", m.group(1)) + " ", s)
    s = re.sub(r"([ء-ي])\1{2,}", r"\1", s)    # a letter drawn out for the cheer: «ماركو ماياااا», «ثااااني» (no Arabic word repeats one 3 times)
    return re.sub(r"(?i)(?<=[a-z])'s\b", "", s)


def join_abd(tt):
    """«عبد الله» and «عبدالله» are one name: glue «عبد» to the next word, on both sides of every comparison."""
    out, i = [], 0
    while i < len(tt):
        if tt[i] == "عبد" and i + 1 < len(tt):
            out.append("عبد" + tt[i + 1]); i += 2
        else:
            out.append(tt[i]); i += 1
    return out


def toks(s):
    return join_abd(norm(prep(s)).split())


def alts(tt):
    """Each token with the forms its Arabic clitics hide («والعراق» -> العراق, «لمنتخب» -> منتخب, «وهدف» -> هدف). Looser than
    the journal's linker (a 3-letter remainder counts): a form still has to match a whole name or keyword to mean anything.
    Also its loose spellings (loose(), marked «~»), which only ever meet the scorers' loose forms."""
    out = []
    for t in tt:
        v = set(ar_variants(t))
        if len(t) >= 4 and t[0] in "وبلفك" and "ء" <= t[1] <= "ي":
            v.add(t[1:])
        for x in list(v):
            v |= loose(x)
        out.append(v)
    return out


# the letters a foreign name is written with either way («هوجو»/«هوغو»/«هوقو», «طمين»/«تمين», «ضياء»/«دياء»)
LOOSE_MAP = str.maketrans({"غ": "ج", "ق": "ج", "ط": "ت", "ص": "س", "ض": "د", "ظ": "ز", "ث": "ت", "ذ": "ز"})


def loose(t):
    """The loose spellings of one Arabic token, each marked «~»: «ال» dropped, the letters of LOOSE_MAP folded, and one long vowel
    (ا/و/ي) or a final «ه» left out. Two tokens that share one are the same name written another way: «طمين»/«تيمين»,
    «الزياني»/«زياني», «أندري»/«أندريه» (2026-11-19: the four goals the matcher missed that night were all spellings)."""
    if len(t) < 3 or not ("ء" <= t[0] <= "ي"):
        return set()
    f = (t[2:] if t.startswith("ال") and len(t) > 4 else t).translate(LOOSE_MAP)
    out = {f}
    if len(f) > 3:
        out |= {f[:i] + f[i + 1:] for i in range(1, len(f)) if f[i] in "اوي" or (f[i] == "ه" and i == len(f) - 1)}
    return {"~" + x for x in out if len(x) >= 3}


def has(al, phrase):
    """phrase (a token tuple) somewhere in the token alternatives."""
    n = len(phrase)
    for i in range(len(al) - n + 1):
        if all(phrase[j] in al[i + j] for j in range(n)):
            return True
    return False


def phrases(words):
    return [tuple(toks(w)) for w in words if toks(w)]


# a summary of the match
HL_WORDS = phrases([
    "highlights", "highlight", "extended highlights", "all goals", "goals and highlights", "match recap", "recap", "resumen",
    "resumen y goles", "goles del partido", "sintesi", "maxi sintesi", "résumé", "resume du match", "buts du match",
    "zusammenfassung", "alle tore", "melhores momentos", "gols da partida", "resumo", "samenvatting",
    "ملخص", "ملخص المباراة", "أهداف مباراة", "أهداف المباراة", "ملخص وأهداف", "جميع الأهداف", "أهداف اللقاء", "ملخص اللقاء"])
# Thmanyah: «… شاهد أهداف المواجهة كاملة» is the match's goals; «أول أهداف المواجهة» one of them (Text.hl)
HL_MATCH_GOALS = phrases(["أهداف المواجهة"])
SUMMARY_WORDS = phrases(["highlights", "highlight", "recap", "resumen", "sintesi", "résumé", "zusammenfassung", "melhores momentos",
                         "resumo", "samenvatting", "ملخص"])
# a goal, or a shot the title says went in (language-specific words only for that channel's language)
GOAL_WORDS = phrases([
    "goal", "gol", "golazo", "golaço", "golo", "goool", "gooool", "scores", "scored", "scoring", "strike", "stunner", "screamer",
    "rocket", "banger", "volley", "header", "heads in", "heads home", "finish", "finishes", "free kick", "freekick", "penalty",
    "spot kick", "tap in", "winner", "match winner", "game winner", "equaliser", "equalizer", "opener", "brace", "hat trick",
    "hattrick", "curler", "bicycle kick", "overhead kick", "nets", "makes it", "doubles the lead", "golpazo",
    "هدف", "الهدف", "هدفا", "هدفين", "ثنائية", "ثلاثية", "هاتريك", "يسجل", "سجل", "يحرز", "أحرز", "تسجيل", "التسجيل", "قذيفة", "صاروخية", "رأسية",
    "ركلة جزاء", "ركلة حرة", "مقصية", "يهز الشباك", "هز الشباك", "هدف التعادل", "هدف الفوز"])
# one of a side's goals, named by its number: «ثاني أهداف الزعيم» is the second goal, «يفتتح أهداف الزعيم» the first (Al Ain's own
# X clips, 2026-11-19); «أهداف» there is not a clip of several goals
ONE_OF_GOALS = {1: ["أول أهداف", "يفتتح أهداف", "افتتح أهداف", "يفتتح التسجيل", "افتتح التسجيل", "افتتاح التسجيل", "أول الأهداف",
                    "أولى أهداف", "شريط الأهداف"],
                2: ["ثاني أهداف", "ثاني الأهداف"], 3: ["ثالث أهداف", "ثالث الأهداف"], 4: ["رابع أهداف", "رابع الأهداف"],
                5: ["خامس أهداف", "خامس الأهداف"]}
# «كلباء يدرك التعادل عن طريقه تيتيه من علامة الجزاء» (Abu Dhabi Sports 2026-11-07) carries no «هدف»
GOAL_WORDS += phrases(["يدرك التعادل", "أدرك التعادل", "يعادل النتيجة", "عادل النتيجة", "يقلص الفارق", "قلص الفارق",
                       "من علامة الجزاء", "تسكن الشباك", "يسكنها الشباك", "يسكن الشباك", "سكنت الشباك"])
GOAL_WORDS += phrases([w for ws in ONE_OF_GOALS.values() for w in ws])
GOAL_WORDS_LANG = {"es": phrases(["anota", "marca", "tanto", "penalti", "penal", "cabezazo", "remate"]),
                   "pt": phrases(["marca", "golaço", "pênalti"]),
                   "it": phrases(["rete", "segna", "rigore", "punizione"]),
                   "fr": phrases(["but", "buteur", "marque", "coup franc", "pénalty"]),
                   "de": phrases(["tor", "treffer", "elfmeter", "trifft"])}
PLURAL_GOALS = phrases(["goals", "gols", "goles", "buts", "tore", "أهداف", "الأهداف", "هدفين", "ثنائية", "هاتريك",
                        "hat trick", "hattrick", "brace", "twice", "double", "doblete", "doppietta"])
MANY_GOALS = phrases(["brace", "twice", "hat trick", "hattrick", "both goals", "doblete", "doppietta", "doublé", "هدفين", "ثنائية",
                      "هاتريك", "ثلاثية"])
# («منطقة الجزاء» is the penalty area: «الجزاء» alone is no penalty)
PEN_WORDS = phrases(["penalty", "penalti", "penal", "pen", "spot kick", "rigore", "elfmeter", "pénalty", "ركلة جزاء", "بلنتي", "جزاء",
                     "علامة الجزاء", "نقطة الجزاء", "ركلة الجزاء"])
OWN_WORDS = phrases(["own goal", "autogol", "autogoal", "autorete", "eigentor", "csc", "contre son camp", "هدف عكسي", "عكسي",
                     "في مرماه", "بالخطأ", "في مرمى فريقه", "خطأ في مرمى"])     # «عمر كيتا يسجل خطأ في مرمى فريقه» (Dubai Sports)
FK_WORDS = phrases(["free kick", "freekick", "ركلة حرة", "tiro libre", "punizione", "coup franc", "freistoss"])
# «هدف التعادل» names the goal that levelled the score; «الهدف الثاني» the team's (or the match's) second goal
EQ_WORDS = phrases(["هدف التعادل", "التعادل", "equaliser", "equalizer", "equalises", "equalizes", "levels it", "el empate", "gol del empate",
                    "pareggio", "égalisation", "ausgleich"])
ORD_WORDS = {1: phrases(["الهدف الأول", "هدف أول", "first goal", "opener", "opening goal", "primer gol", "primo gol", "premier but"]),
             2: phrases(["الهدف الثاني", "second goal", "segundo gol", "secondo gol", "deuxième but", "يضاعف النتيجة", "ضاعف النتيجة"]),
             3: phrases(["الهدف الثالث", "third goal", "tercer gol", "terzo gol", "troisième but"]),
             4: phrases(["الهدف الرابع", "fourth goal", "cuarto gol", "quarto gol"]),
             5: phrases(["الهدف الخامس", "fifth goal", "quinto gol"]),
             6: phrases(["الهدف السادس"]), 7: phrases(["الهدف السابع"]), 8: phrases(["الهدف الثامن"]), 9: phrases(["الهدف التاسع"]),
             10: phrases(["الهدف العاشر"])}
for _n, _ws in ONE_OF_GOALS.items():
    ORD_WORDS[_n] += phrases(_ws)
ONE_OF = [p for ws in ONE_OF_GOALS.values() for p in phrases(ws)]
# the number after «هدف» with the side between, «هدف الوصل الثاني», «هدف حتا الأول», «بهدف ثان للوصل» (Dubai Sports and Abu Dhabi
# Sports, 2026-11-19); a word of BREAK_ORD ends the look («هدف في الشوط الثاني» is the half's, «هدف التعادل الثاني» the
# equaliser's, «الهدف الدولي الأول» the player's own)
GOAL_TOK = {toks(w)[0] for w in ["هدف", "الهدف", "بهدف", "هدفا"]}
ORD_TOK = {toks(w)[0]: n for n, ws in {1: ["الأول"], 2: ["الثاني", "ثاني", "ثان"], 3: ["الثالث", "ثالث"], 4: ["الرابع", "رابع"],
                                        5: ["الخامس", "خامس"], 6: ["السادس", "سادس"], 7: ["السابع", "سابع"],
                                        8: ["الثامن", "ثامن"], 9: ["التاسع", "تاسع"], 10: ["العاشر", "عاشر"]}.items() for w in ws}
# «لا يكتفي بهدف واحد ويسجل الثاني له والثالث لفريقه» (Thmanyah, Al-Bulaihi 2026-10-22) is his second and his team's third: a verb
# or «واحد» ends the look too
BREAK_ORD = {t for w in ["في", "من", "خلال", "الشوط", "شوط", "الدقيقة", "دقيقة", "الجولة", "جولة", "الوقت", "مع", "على", "عن",
                         "بعد", "قبل", "التعادل", "الفوز", "له", "الدولي", "الشخصي", "الاحترافي", "الموسم", "واحد", "يسجل", "سجل", "تمنح", "يمنح", "منح",
                         "يحرز", "أحرز", "يضيف", "أضاف", "يكتفي", "يصنع"] for t in toks(w)}


SCORE_VERB = {toks(w)[0] for w in ["يسجل", "سجل", "يحرز", "أحرز", "يضيف", "أضاف", "يقتنص", "مسجلا", "مسجلاً"]}


def goal_number(tt):
    for i, t in enumerate(tt):
        # «أغوديلو يسجل الثالث للنصر والثاني له» (Abu Dhabi Sports 2026-11-08): the side's number right after the verb, never
        # the scorer's own («الثاني له»)
        if (t in SCORE_VERB or (t[:1] == "و" and t[1:] in SCORE_VERB)) and i + 1 < len(tt) and tt[i + 1] in ORD_TOK \
                and (i + 2 >= len(tt) or tt[i + 2] != "له"):
            return ORD_TOK[tt[i + 1]]
        if t in GOAL_TOK:
            for j, u in enumerate(tt[i + 1:i + 4], i + 1):
                if u in ORD_TOK:
                    # «هدف كريستيانو رونالدو الأول والثاني للنصر»: his first, the side's second: no one number
                    if j + 1 < len(tt) and tt[j + 1][:1] == "و" and tt[j + 1][1:] in ORD_TOK:
                        return None
                    return ORD_TOK[u]
                if u in BREAK_ORD or (u[:1] == "و" and u[1:] in BREAK_ORD) or u.isdigit() or u in GOAL_TOK:
                    break
    return None

# never a match summary or a goal clip
NEG_ALWAYS = phrases([
    "live", "livestream", "live stream", "watch live", "en vivo", "en directo", "en direct", "in diretta", "diretta", "relive",
    "re live", "watchalong", "watch along", "مباشر", "بث مباشر", "البث المباشر", "full match", "full game", "المباراة كاملة",
    "partido completo", "match complet", "partita completa", "jogo completo", "ganzes spiel", "preview", "pre match", "prematch",
    "build up", "previa", "avant match", "vorbericht", "قبل المباراة", "قبل مواجهة", "قبل لقاء", "استعدادات", "استعدادا",
    "تحضيرات", "press conference", "presser", "news conference", "interview", "interviews", "reaction", "reacts", "react",
    "post match", "رد فعل", "مؤتمر", "المؤتمر الصحفي", "تصريحات", "تصريح", "يتحدث", "حديث", "rueda de prensa", "declaraciones",
    "entrevista", "conference de presse", "pressekonferenz", "conferenza stampa", "intervista", "training", "trains",
    "entrenamiento", "entrainement", "allenamento", "تدريب", "تدريبات", "التدريبات", "behind the scenes", "كواليس", "inside",
    "tunnel", "all access", "vlog", "unseen", "efootball", "pes", "simulation", "gameplay", "prediction", "predictions",
    "توقعات", "توقع", "pronostico", "podcast", "بودكاست", "برنامج", "الاستوديو التحليلي", "studio", "استديو", "استوديو", "محلل", "يشرح", "episode", "حلقة", "الحلقة",
    "analysis", "تحليل", "ردة فعل", "يشيد", "بحثا عن", "يبحث عن", "تبحث عن", "brawl", "fight", "scuffle", "عراك", "شجار", "fans", "جماهير", "الجماهير", "المدرجات", "trailer",
    "promo", "tickets", "تذاكر", "kit", "جولة خاصة", "تغطية خاصة",
    # another sport between the same two countries (a broadcaster's channel carries them all)
    "volleyball", "voleibol", "basketball", "baloncesto", "basket", "handball", "balonmano", "tennis", "tenis", "futsal", "rugby",
    "cricket", "beach soccer", "esports", "efootball", "nba", "golf", "boxing", "ufc", "mma", "padel", "كرة الطائرة", "الطائرة",
    "كرة السلة", "السلة", "كرة اليد", "اليد", "التنس", "كرة الصالات", "الصالات", "الشاطئية", "الملاكمة", "الجولف", "كرة الماء",
    "البادل", "الرياضات الإلكترونية", "ألعاب القوى", "السباحة", "الفروسية", "الهجن", "جوجيتسو", "فورمولا"])
# women's and youth football (the match itself is checked for a youth side before a youth word is held against a video)
WOMEN = phrases([
    "women", "womens", "woman", "ladies", "femenino", "femenina", "femeni", "feminine", "feminin", "féminine", "frauen", "donne",
    "femminile", "wsl", "nwsl", "uwcl", "liga f", "d1 arkema", "wafcon", "lionesses", "matildas", "uswnt", "wnt", "banyana",
    "super falcons", "nadeshiko", "football ferns", "lady", "girls", "سيدات", "للسيدات", "السيدات", "النسائي", "نسائي", "النسائية",
    "الفتيات", "لبؤات", "femenil", "awfc", "lfcw", "mcwfc", "cfcw", "mufcw", "fcbfemeni", "wwc", "fifawwc", "barclayswsl"])
YOUTH = phrases([
    "primavera", "juvenil", "juveniles", "castilla", "academy", "youth", "youth league", "pl2", "premier league 2", "next gen",
    "reserves", "reserve", "friendship cup", "للناشئين", "الناشئين", "ناشئين", "للشباب", "منتخب الشباب", "الأولمبي",
    "المنتخب الأولمبي", "الرديف", "أكاديمية", "juniors cup"])
YOUTH_AGE = re.compile(r"(?i)(?:\bu[- ]?|\bsub[- ]?|\bunder[- ]?|تحت\s*|\bu)(1[3-9]|2[0-3])\b|\b(1[3-9]|2[0-3])s\b")
# a compilation or an old match: never a goal clip; a summary only when its score is this match's final score
NEG_OLD = phrases([
    "throwback", "on this day", "rewind", "flashback", "memories", "memory", "ذكريات", "من الذاكرة", "زمان", "legends", "legend",
    "classic", "classics", "retro", "vintage", "all time", "best goals", "best of", "top 10", "top 5", "top ten",
    "top five", "top 20", "ranking", "every goal", "all the goals", "goals of the", "of the month", "of the season", "so far",
    "this season", "season so far", "career", "compilation", "mix", "افضل اهداف", "أجمل أهداف", "أجمل", "أفضل", "اهداف الجولة",
    "هدف الشهر", "هدف الموسم", "goal of the month", "goal of the season", "vote", "تصويت", "mejores goles", "los mejores",
    "i migliori", "les plus beaux", "melhores gols", "milestone", "anniversary", "years ago", "first goals", "100 goals",
    "all goals of", "every free kick", "goals in", "في الموسم", "هذا الموسم", "مسيرة"])
# a goal clip that is something else: a save, a miss, an assist, a disallowed goal, a skill
NEG_GOAL = phrases([
    "assist", "assists", "save", "saves", "saved", "تصدي", "تصديات", "atajada", "atajadon", "parata", "parade", "miss", "missed",
    "misses", "ضائع", "يهدر", "أهدر", "إهدار", "falla", "disallowed", "ruled out", "ملغي", "إلغاء", "الغاء", "anulado",
    "annullato", "offside", "تسلل", "var", "skills", "skill", "nutmeg", "dribble", "مهارة", "مهارات", "woodwork", "post", "crossbar",
    "القائم", "العارضة", "celebration", "celebrations", "احتفال", "reaction", "red card", "طرد", "tackle", "block", "clearance",
    "celebrando", "celebra", "festejo", "festejos", "festeja", "festeggia", "festeggiamenti", "célébration", "comemora",
    "comemoração", "jubel", "يحتفل", "احتفالية",
    # «… لكن حكم اللقاء يُلغيه بداعي التسلل» (Thmanyah 2026-10-24): the word with its article, and the referee's verb
    "التسلل", "يلغي", "يلغيه", "احتفالا",
    # «كاراسكو عن تغريدة نادي الشباب أثناء تنفيذه لـ ركلة حرة نتج عنها هدف ثاني للشباب» (Thmanyah 2026-11-01): him on a tweet
    "تغريدة", "تغريدته",
    "goal line", "chance", "chances", "فرصة", "almost", "nearly", "so close", "close call", "denied", "no goal", "not a goal", "كاد",
    "كادت", "قريب", "casi", "quasi", "presque", "beinahe", "atajadón", "حارس", "keeper", "goalkeeper"])
# the woodwork, which a title may name before the rebound that went in («القائم يرفض تسديدة كاكو.. والحسين رحيمي يكمل المهمة …
# تمنح العين الهدف الثاني», Abu Dhabi Sports 2026-11-19): not held against a clip that also says which goal it was (that number
# is then checked against the goal's)
WOODWORK = phrases(["woodwork", "post", "crossbar", "القائم", "العارضة"])
# the word itself (the rule that picks the match's only goal so far needs it; a «strike» or a «penalty» may be anything)
GOAL_STRICT = phrases(["goal", "gol", "golazo", "golaço", "golo", "goool", "gooool", "gool", "هدف", "الهدف", "هدفا"])
GOAL_STRICT_LANG = {"fr": phrases(["but"]), "de": phrases(["tor"]), "it": phrases(["rete"])}
# between «goal» and the team it is for: «GOAL FOR PERU», «¡GOOL DE MÉXICO!», «هدف لمنتخب عمان». A word of these has to be
# there: «¡GOLAZO! Mexico vs Peru» is any goal of that match (the home side is only written first)
LINK = {"for", "de", "del", "by", "fur", "für", "pour", "per", "para", "منتخب", "المنتخب", "لمنتخب", "للمنتخب", "لـ"}
ARTICLE = {"the", "la", "el", "le", "di", "du", "a", "l"}
FLAG = re.compile(r"((?:[\U0001F1E6-\U0001F1FF]{2})|\U0001F3F4[\U000E0061-\U000E007A]+\U000E007F)\s*(?:\U0001F19A|vs\.?|v|x|×|-|–|—)\s*"
                  r"((?:[\U0001F1E6-\U0001F1FF]{2})|\U0001F3F4[\U000E0061-\U000E007A]+\U000E007F)", re.I)


def flag_iso(f):
    """🇯🇴 -> JO; the England/Scotland/Wales tag flags -> GB-ENG / GB-SCT / GB-WLS."""
    if f.startswith("\U0001F3F4"):
        tag = "".join(chr(ord(c) - 0xE0000) for c in f[1:-1]).upper()        # "GBENG"
        return {"GBENG": "GB-ENG", "GBSCT": "GB-SCT", "GBWLS": "GB-WLS"}.get(tag)
    return "".join(chr(ord(c) - 0x1F1E6 + 65) for c in f)
MONTHS = {m: i + 1 for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august", "september",
                                           "october", "november", "december"])}
MONTHS.update({norm(m): i + 1 for i, m in enumerate(["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر",
                                                      "أكتوبر", "نوفمبر", "ديسمبر"])})
MONTHS.update({"ايار": 5, "حزيران": 6, "تموز": 7, "اب": 8, "ايلول": 9, "تشرين الاول": 10})

SCORE = re.compile(r"(?<![\d/.:+])(\d{1,2})\s*(?:-|–|—|:|×|x|X)\s*(\d{1,2})(?![\d/.:]|\s*[-–/]\s*\d)")
# a result in words, «بهدفين مقابل واحد», «بهدف دون رد», «بهدف لمثله», «بأربعة أهداف مقابل هدف واحد», «بخماسية لهدفين» (Arryadia's
# post of every Botola match on X, 2026-11-20); «برباعية» alone says four to how many: no score
_WN = {"هدف": 1, "هدفا": 1, "واحد": 1, "هدف واحد": 1, "هدفين": 2, "هدفان": 2, "اثنين": 2, "ثلاثية": 3, "ثلاثة": 3, "ثلاث": 3,
       "رباعية": 4, "أربعة": 4, "اربعة": 4, "خماسية": 5, "خمسة": 5, "سداسية": 6, "ستة": 6, "سباعية": 7, "سبعة": 7}
WORD_RESULT = re.compile(
    r"ب(هدفين|هدفان|هدف|ثلاثية|رباعية|خماسية|سداسية|سباعية|(?:ثلاثة|أربعة|اربعة|خمسة|ستة|سبعة)\s+[أا]هداف)\s+"
    r"(?:(نظيف\w*|دون\s+رد|بدون\s+رد)|(لمثله|لمثلهما)|(?:مقابل\s+|ل)(هدف\s+واحد|هدفين|هدف|واحد|ثلاثة|ثلاث|اثنين))")


def word_result(raw):
    out = []
    for m in WORD_RESULT.finditer(raw or ""):
        a = _WN.get(m.group(1).split()[0], 0)
        b = 0 if m.group(2) else a if m.group(3) else _WN.get(m.group(4), 0)
        if a and (b or m.group(2)):
            out.append((a, b))
    if not out and re.search(r"تعادل\s+سلبي|بدون\s+[أا]هداف", raw or ""):
        out.append((0, 0))
    return out[:1]


# Dubai Sports' score after the goal, a hashtag and a number per side on two lines: «#الوصل 2\n#حتا 0» (2026-11-19). Not a
# keycap («#أبوظبي_الرياضية 1⃣» is Abu Dhabi Sports' channel number)
TAG_SCORE = re.compile(r"#[^\s#:]+:?[ \t]+(\d{1,2})(?![\d⃣])[ \t]*\n?\s*#[^\s#:]+:?[ \t]+(\d{1,2})(?![\d⃣])")
HIS_COUNT = re.compile(r"(?:هدفه|هدفها)\s+(الأول|الثاني|الثالث|الرابع|الخامس)|(أول|ثاني|ثالث|رابع|خامس)\s+[أا]هدافه")
ORD_N = {"الأول": 1, "أول": 1, "الثاني": 2, "ثاني": 2, "الثالث": 3, "ثالث": 3, "الرابع": 4, "رابع": 4, "الخامس": 5, "خامس": 5}
SEASON_WORDS = re.compile(r"الموسم|موسم|في الدوري|بقميص|مع (?:نادي|فريق)?\s*\S+\s+(?:هذا|في)")
SCORE_VERB_RE = re.compile(r"(?<!\S)[وف]?(?:يسج|سج|يحرز|أحرز|احرز|يضيف|أضاف|يقتنص|مسج)")
NOT_EQ = re.compile(r"(?:يكسر|كسر|تكسر)\s+التعادل|بعد\s+(?:هدف\s+)?التعادل")
CONFIRMED = re.compile(r"(?:تؤكد|يؤكد|أكدت|اكدت)\s+صحة|عدم\s+وجود\s+تسلل|يحتسب|احتساب")
SAVED = re.compile(r"لكن\s+(?:\S+\s+){0,4}[وف]?(?:يتصدى|تصدى|يتصدي|تصدي)")
DENIED = re.compile(r"(?<!\S)[وف]?(?:يحرم|تحرم|حرم|يمنع|تمنع|منع)\S*\s+(?:\S+\s+){0,3}من\s+(?:تسجيل|هدف|الهدف)")
# keycap digits («#النصر: 1⃣», «الوحدة 3️⃣✖️0️⃣ خورفكان», Dubai and Sharjah Sports) are digits, «✖» a score's cross
KEYCAP = re.compile("(\\d)️?⃣")
SEASON = re.compile(r"(?<!\d)(20\d\d)\s*[/-]\s*((?:20)?\d\d)(?!\d)|(?<![\d/])(\d\d)/(\d\d)(?![\d/])")
YEAR = re.compile(r"(?<![\d/.-])(19\d\d|20\d\d)(?![\d/.-])")
DATE = re.compile(r"(?<!\d)(\d{1,2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(20\d\d)(?!\d)|(?<!\d)(20\d\d)-(\d\d)-(\d\d)(?!\d)")
MINUTE = re.compile(r"(?<![\d.:/-])(\d{1,3})\s*(?:\+\s*(\d{1,2}))?\s*['’′](?!\w)|(?:الدقيقة|الدقيقه|minute|minuto|min\.?)\s*(\d{1,3})(?:\s*\+\s*(\d{1,2}))?"
                    r"|(?<!\d)(\d{1,3})(?:st|nd|rd|th)[\s-]+min"
                    r"|(?<!\w)د\s?(\d{1,3})(?:\s*\+\s*(\d{1,2}))?(?!\d)", re.I)            # «د43:» (Al Ain's clips)


def vetoed(card, goal=True):
    """Why a card kept from an earlier run is turned down by today's word lists, or None. The backfill (media-extra.json, the
    published files) only ever added, so a veto word added later never reached what it had filed (Mané's celebration, a talk
    show on Ronaldo's three goals, 2026-11-20). FotMob's own link is not judged by its title."""
    if card.get("found_by") == "fotmob":
        return None
    tx = Text(card.get("title") or "")
    return tx.neg or (tx.neg_goal if goal else None)


JOY = toks("فرحة")


class Text:
    """Everything the checks need from a title (and the first lines of a description)."""

    def __init__(self, title, desc="", lang="en"):
        self.raw = unicodedata.normalize("NFKC", BIDI.sub("", (title or "").translate(AR_DIGITS)))
        self.raw = KEYCAP.sub(r"\1", self.raw).replace("✖", "×").replace("️", "")
        self.tt = toks(title)
        self.al = alts(self.tt)
        head = (desc or "")[:200]
        self.dal = alts(toks(head))                          # the description's head: women/youth words only
        self.lang = lang
        self.hl = any(has(self.al, p) for p in HL_WORDS) or \
            (any(has(self.al, p) for p in HL_MATCH_GOALS) and not any(has(self.al, p) for p in ONE_OF))
        self.summary = any(has(self.al, p) for p in SUMMARY_WORDS)       # a summary, not only the goals («أهداف المباراة»)
        gw = GOAL_WORDS + GOAL_WORDS_LANG.get(lang, [])
        self.goal = any(has(self.al, p) for p in gw) or bool(re.search(r"(?i)\bgo{2,}l\b|\bgo+la[cç]o\b", self.raw))
        # «Full Match Highlights» (MLS) is a summary of the whole match, not the replay «FULL MATCH»
        full_hl = has(self.al, ("full", "match", "highlights")) or has(self.al, ("full", "game", "highlights"))
        self.neg = next((" ".join(p) for p in NEG_ALWAYS if has(self.al, p) and not (full_hl and p[:1] == ("full",))), None)
        # a show segment: the title ends with the show and its host, «… | المنصة مع تركي العجمة» (Thmanyah's YouTube, 2026-10-29,
        # on all three of Ronaldo's goals); a post's own tail is its hashtags
        tail = self.raw.rsplit("|", 1)[1] if "|" in self.raw else ""
        if not self.neg and "#" not in tail and "مع" in toks(tail):
            self.neg = "a show («| … مع …»)"
        self.women = next((" ".join(p) for p in WOMEN if has(self.al, p) or has(self.dal, p)), None)
        self.youth = next((" ".join(p) for p in YOUTH if has(self.al, p) or has(self.dal, p)), None)
        ages = [int(a or b) for a, b in YOUTH_AGE.findall(self.raw + " " + prep(head))]
        self.youth_age = ages[0] if ages else None
        self.old = next((" ".join(p) for p in NEG_OLD if has(self.al, p)), None)
        # «ويلفريد كانقا يسجّل ثالث أهدافه في الدوري هذا الموسم» is the goal, his third of the season (Thmanyah 2026-10-18): a
        # scorer's count of the season is no compilation, and never the side's number; «هدفه الثاني في المواجهة» is his second
        # of the match (his_n)
        hc = HIS_COUNT.search(self.raw)
        season = bool(SEASON_WORDS.search(self.raw))
        if self.old and hc and season and SCORE_VERB_RE.search(self.raw):
            self.old = None
        self.his_n = ORD_N.get(hc.group(1) or hc.group(2)) if hc and not season else None
        raw_ord = HIS_COUNT.sub(" ", self.raw)
        tt_ord = toks(raw_ord)
        al_ord = alts(tt_ord) if raw_ord != self.raw else self.al
        # «بنفس سيناريو الهدف الأول.. سعيد عزت … ويضاعف النتيجة» (Abu Dhabi Sports 2026-10-22) is the second goal, made like the
        # first: two numbers in one title tell no goal apart (ord_clash), and the clip goes on none
        ords = ({n for n, ps in ORD_WORDS.items() if any(has(al_ord, p) for p in ps)} | {goal_number(tt_ord)}) - {None}
        self.ordinal = next(iter(ords)) if len(ords) == 1 else None
        self.ord_clash = len(ords) > 1
        self.neg_goal = next((" ".join(p) for p in NEG_GOAL if has(self.al, p) and not (self.ordinal and p in WOODWORK)), None)
        # «فرحة ساديو ماني بهدف التقدّم» is the celebration; «… يسجل … لتتعالى فرحة اللاعبين» (Sharjah 2026-11-19) is the goal
        # (its first Arabic word: «Siiiiiiiiuuuuu 🐐 فرحة رونالدو بثاني أهداف النصر», Thmanyah 2026-10-31)
        # «تقنية الفيديو تؤكد صحة هدف أوكو بعدم وجود تسلل» confirms the goal; «حسام عوار يستغل خسارة حارس أبها للكرة ويسجّل الهدف الأول»
        # is the goal after the keeper's mistake (Thmanyah 2026-10-24/30)
        if self.neg_goal in ("تسلل", "التسلل", "var") and CONFIRMED.search(self.raw):
            self.neg_goal = None
        if self.neg_goal in ("حارس", "keeper", "goalkeeper") and SCORE_VERB_RE.search(self.raw):
            self.neg_goal = None
        if not self.neg_goal and [t for t in self.tt if AR_LETTERS.fullmatch(t)][:1] == JOY:
            self.neg_goal = "فرحة"
        # «القائم يحرم الشامي من تسجيل الهدف الأول», «… ويحرم سبورتي من الهدف الثاني»: a post, a save (2026-11-20); «هدف قاتل يحرم
        # الهلال من الفوز» is still a goal
        if not self.neg_goal and DENIED.search(self.raw):
            self.neg_goal = "a goal denied"
        # «كاراسكو يطلق تسديدة صاروخية، لكن عبدالله عبده يتصدى لها ببراعة» is the save; «تسديدة يتصدى لها أمين بخاري، لكن تسديدة ثانية
        # من لاكازيت يحقق بها الهدف» the goal after it
        if not self.neg_goal and SAVED.search(self.raw):
            self.neg_goal = "saved"
        self.plural = any(has(self.al, p) for p in PLURAL_GOALS) and not self.hl and not any(has(self.al, p) for p in ONE_OF)
        self.many = any(has(self.al, p) for p in MANY_GOALS)
        self.pen = any(has(self.al, p) for p in PEN_WORDS)
        self.own = any(has(self.al, p) for p in OWN_WORDS)
        self.fk = any(has(self.al, p) for p in FK_WORDS)
        # «يكسر التعادل» breaks the tie, «وبعد هدف التعادل يعود ليتقدم» is the lead after it (Thmanyah 2026-10-24/29)
        self.eq = any(has(self.al, p) for p in EQ_WORDS) and not NOT_EQ.search(self.raw)
        strict = GOAL_STRICT + GOAL_STRICT_LANG.get(lang, [])
        self.goal_at = [i for i in range(len(self.al)) if any(p[0] in self.al[i] and has(self.al[i:i + len(p)], p) for p in strict)]
        self.flags = [(flag_iso(a), flag_iso(b)) for a, b in FLAG.findall(title or "")]   # «🇯🇴 🆚 🇸🇾»
        self.scores = [(int(a), int(b)) for a, b in SCORE.findall(self.raw) + TAG_SCORE.findall(self.raw) if int(a) <= 15 and int(b) <= 15]
        self.result_scores = word_result(self.raw)
        # «العين 2 - 1 الظفرة | الجولة 9 - …»: a head with one score may be a result alone, Abu Dhabi Sports' name for its
        # highlights (2026-11-19); result_title() checks that the rest of the head is the two teams' names
        head = self.raw.split("|")[0]
        self.result_head = toks(head) if len(SCORE.findall(head)) == 1 else None
        self.seasons, self.years, self.dates, self.minutes = [], [], [], []
        for m in SEASON.finditer(self.raw):
            if m.group(1):
                a, b = int(m.group(1)), int(m.group(2)[-2:])
            else:
                a, b = 2000 + int(m.group(3)), int(m.group(4))
            if (a + 1) % 100 == b:
                self.seasons.append(a)
        stripped = SEASON.sub(" ", DATE.sub(" ", self.raw))
        self.years = [int(y) for y in YEAR.findall(stripped)]
        for m in DATE.finditer(self.raw):
            if m.group(4):
                self.dates.append([(int(m.group(4)), int(m.group(5)), int(m.group(6)))])
            else:
                d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                self.dates.append([(y, mo, d), (y, d, mo)])      # d-m-y or the US m/d/y
        for m in re.finditer(r"(\d{1,2})\s+([^\W\d_]+(?:\s+[^\W\d_]+)?)\s+(20\d\d)", norm(prep(title))):
            mo = MONTHS.get(m.group(2)) or MONTHS.get(m.group(2).split()[0])
            if mo:
                self.dates.append([(int(m.group(3)), mo, int(m.group(1)))])
        for m in MINUTE.finditer(self.raw):
            mm = m.group(1) or m.group(3) or m.group(5) or m.group(6)
            if mm and int(mm) <= 130:
                self.minutes.append((int(mm), int(m.group(2) or m.group(4) or m.group(7) or 0)))


# ------------------------------------------------------------------------------------------------ names
LAT_AFFIX = {"fc", "cf", "sc", "ac", "afc", "as", "ss", "ssc", "us", "ud", "cd", "rc", "rcd", "sd", "ca", "cp", "sv", "vfb", "vfl",
             "tsg", "fsv", "bsc", "ogc", "osc", "losc", "sfc", "fk", "sk", "nk", "bk", "club", "cultural", "calcio", "1", "04", "05",
             "cf", "kfc", "saudi"}
GENERIC = {"real", "united", "city", "inter", "sporting", "athletic", "atletico", "athletico", "national", "olympic", "olympique",
           "union", "racing", "club", "town", "rovers", "wanderers", "albion", "hotspur", "the", "al", "el", "sport", "sports",
           "stars", "star", "young", "boys", "county", "borussia", "eintracht", "dynamo", "dinamo", "deportivo", "nacional",
           "independiente", "instituto", "central", "juniors", "junior", "fc", "sc", "ac", "cf", "cd", "saint", "san", "santa",
           "st", "paris", "madrid", "milan", "manchester", "munchen", "munich", "lisbon", "rome", "roma", "como", "nice", "lens",
           "angers", "remo", "bahia", "tigre", "union", "vitoria", "santos", "america", "guarani", "liverpool", "everton",
           "الاتحاد", "الاهلي", "النصر", "الشباب", "الوحده", "الجزيره", "العربي", "الشرطه", "الهلال", "الريان", "الساحل",
           "المصري", "الترجي", "النجم", "الوداد", "الرجاء", "الجيش", "القادسيه", "الخليج", "الفتح", "التعاون", "الوصل",
           "العين", "الظفره", "منتخب", "المنتخب", "نادي", "فريق", "يونايتد", "سيتي", "ريال", "انتر", "قطر", "الكويت", "عمان"}
AR_PREFIX = {"نادي", "فريق", "منتخب", "المنتخب"}
# given names that are also written last («حامد عبد الله»): never a surname on their own
AR_GIVEN = {norm(x) for x in AR_STOP} | {norm(x) for x in [
    "حامد", "حمد", "ياسين", "يونس", "إسماعيل", "إبراهيم", "عماد", "وليد", "أسامة", "شريف", "عمرو", "هشام", "نبيل", "كمال",
    "زكريا", "سفيان", "حمزة", "أنس", "أيوب", "عثمان", "يحيى", "آدم", "نادر", "بلال", "مروان", "فراس", "غازي", "صلاح", "عبده",
    "حسام", "رضا", "مهند", "معاذ", "ماهر", "باسم", "وائل", "رامي", "شادي", "فادي", "عصام", "سامر", "مجدي", "لؤي", "قاسم",
    "مصطفى", "عيسى", "موسى", "مالك", "خليل", "سليمان", "داود", "هاني", "عادل", "عبدالرحمن", "عبدالعزيز", "عبدالله"]}


def _clean(tt):
    return [t for t in tt if t not in PARTICLES]


def team_forms(names_latin, names_ar, national=False):
    """-> {token tuple: strength}; strength 2 = names the team alone, 1 = only next to the other team or on its own channel.
    A national team's country name is strong («الكويت», «Oman»); the same word as a club's name is weak (Kuwait SC «نادي الكويت»).
    «المنتخب العماني» stays whole: a nisba alone («العماني») is anyone from Oman."""
    out = {}

    def put(tt, st=None):
        tt = tuple(t for t in tt if t)
        if not tt or (len(tt) == 1 and len(tt[0]) < 3):
            return
        if st is None:
            one = len(tt) == 1
            st = 1 if one and (tt[0].isdigit() or len(tt[0]) < (3 if national else 4) or (not national and tt[0] in GENERIC)) else 2
        out[tt] = max(out.get(tt, 0), st)

    for n in names_latin:
        tt = toks(n)
        if not tt:
            continue
        put(tt); put(_clean(tt))
        core = [t for t in _clean(tt)]
        while core and core[0] in LAT_AFFIX:
            core = core[1:]
        while core and core[-1] in LAT_AFFIX:
            core = core[:-1]
        put(core)
        if core and core[0] in ("al", "el") and len(core) > 1:     # «Al-Hilal» -> «hilal», «alhilal»
            put(core[1:]); put(["".join(core[:2])] + core[2:])
    for n in names_ar:
        tt = toks(n)
        if not tt:
            continue
        put(tt)
        if not national:
            put([t for t in tt if t not in AR_PREFIX])
    return out


def player_forms(latin, ars, nick=()):
    """-> {token tuple: strength}: 3 = full name, 2 = a surname or a one-word name that is long and not common, 1 = weak."""
    out = {}

    def put(tt, st):
        tt = tuple(tt)
        if tt and (len(tt) > 1 or len(tt[0]) >= 3):
            out[tt] = max(out.get(tt, 0), st)

    for n in [x for x in [latin] if x and x != "<TBD>"]:
        tt = toks(n)
        if not tt:
            continue
        if len(tt) == 1:
            put(tt, 2 if len(tt[0]) >= 5 and tt[0] not in LATIN_STOP else 1)
            continue
        put(tt, 3); put(_clean(tt), 3)
        last = tt[-1]
        if tt[-2] in ("al", "el", "ben", "bin", "abu", "ibn", "di", "de", "da", "van", "von", "dos", "le", "la"):
            put(tt[-2:], 2); put(["".join(tt[-2:])], 2)
        if len(last) >= 5 and last not in LATIN_STOP:
            put([last], 2)
        if len(tt) >= 3:                                  # «Abdullah Al Salem» -> «Abdullah Salem» is not a form; the first + last is
            put([tt[0], last], 3)
    # «أحمد نور الله» is written «أحمد نورالله» too (Abu Dhabi Sports, Kalba 2026-11-07): both ways
    ars = list(ars) + [re.sub(r"(\S)\s+(الله|الدين)(?!\w)", r"\1\2", n) for n in ars] + \
        [re.sub(r"(\S{2,})(?<!عبد)(الله|الدين)(?!\w)", r"\1 \2", n) for n in ars]
    for n in dict.fromkeys(ars):
        tt = [t for t in toks(n) if t]
        if not tt:
            continue
        put(tt, 3 if len(tt) > 1 else (2 if len(tt[0]) >= 5 else 1))
        if len(tt) >= 3:
            put([tt[0], tt[-1]], 3)                       # «ناصر سلطان سيف الرواحي» -> «ناصر الرواحي»
        last = tt[-1]
        # a surname alone: a family name («الحمدان», «الرواحي») or a long one that is not also a given name («حامد عبد الله»
        # is Hamed the first name; «جيان» of Afena-Gyan is «Jean» in another title)
        if len(tt) > 1 and last not in AR_GIVEN and len(last) >= 5:
            put([last], 2)
    for n in nick:
        tt = toks(n)
        if tt:
            put(tt, 3 if len(tt) > 1 or len(tt[0]) >= 5 else 2)
    return out


# the graph's names for Al Tararwa held «منتخب الكويت تحت 21 سنة لكرة القدم» (a Wikidata label of his under-21 side), and its
# «القدم» named him in every Kuwaiti post that says «لكرة القدم» (2026-11-20); Hugo's «هوغو (لاعب كرة قدم مواليد 2001)» is «هوغو»
NOT_A_PERSON = {t for w in ["منتخب", "المنتخب", "نادي", "فريق", "تحت", "سنة", "عاما", "لكرة", "كرة", "القدم", "قدم", "لاعب",
                            "مواليد", "الأولمبي", "الرديف", "أكاديمية"] for t in toks(w)}


def person_name(n):
    """The name without a bracketed note, or None when it is not a person's (a team, an age group: NOT_A_PERSON, digits, or more
    than eight words: FotMob's «أنطونيو فالمور أسيس دا سيلفا جونيور» for Juninho is six, and its «أنطونيو جونيور» is how Abu Dhabi
    Sports names him)."""
    n = re.sub(r"\s*[(\[].*?[)\]]\s*", " ", n or "").strip()
    tt = toks(n)
    if not tt or len(tt) > 8 or re.search(r"\d", n) or set(tt) & NOT_A_PERSON:
        return None
    return n


class Names:
    """Name data: teams.json, names/*.json, news/aliases.yaml, news/nations.json, FotMob's Arabic map when present, and the
    Tifo graph's other Arabic names per player (`player_aliases`: {FotMob player id: [Arabic name, ...]}, PLAYER_ALIASES)."""

    def __init__(self, teams=None, players_ar=None, clubs_ar=None, fm=None, aliases=None, nations=None, national_comps=frozenset(),
                 player_aliases=None):
        self.teams = teams or {}
        self.players_ar = players_ar or {}
        self.player_aliases = player_aliases or {}
        self.clubs_ar = clubs_ar or {}
        self.fm = fm or {}
        self.nations = nations or {}
        self.national_comps = set(national_comps)
        al = aliases or {}
        self.team_alias = {}
        for a, target in (al.get("teams") or {}).items():
            self.team_alias.setdefault(norm(target), []).append(a)
        for a, target in (al.get("media_teams") or {}).items():
            self.team_alias.setdefault(norm(target), []).append(a)
        self.people = {}
        for a, target in (al.get("people") or {}).items():
            self.people.setdefault(norm(target), []).append(a)
        self._tf, self._pf, self._known = {}, {}, None

    def iso_of(self, team):
        t = self.teams.get(str(team.get("id"))) or {}
        c = t.get("country") or {}
        if c.get("national") and c.get("iso2"):
            return c["iso2"]
        return (self.nations.get("fotmob") or {}).get(team.get("name")) or (self.nations.get("en") or {}).get(team.get("name"))

    def team(self, team, national):
        key = (team.get("id"), national)
        if key in self._tf:
            return self._tf[key]
        tj = self.teams.get(str(team.get("id"))) or {}
        lat = [team.get("name"), tj.get("name")] + self.team_alias.get(norm(team.get("name") or ""), [])
        ar = [team.get("name_ar"), tj.get("name_ar"), (self.clubs_ar.get(str(team.get("id"))) or {}).get("ar"),
              (self.fm.get("teams") or {}).get(str(team.get("id")))]
        if national:
            iso = self.iso_of(team)
            for n in (self.nations.get("names") or {}).get(iso, []) if iso else []:
                (ar if re.search("[؀-ۿ]", n) else lat).append(n)
        f = team_forms([x for x in lat if x], [x for x in ar if x], national)
        self._tf[key] = f
        return f

    def arabic(self, pid):
        """Every Arabic name held for the player that is a person's name (person_name())."""
        ars = [(self.players_ar.get(str(pid)) or {}).get("ar"), (self.fm.get("players") or {}).get(str(pid))] + \
              list(self.player_aliases.get(str(pid)) or [])
        return [n for n in (person_name(x) for x in ars if x) if n]

    def player(self, pid, name):
        if pid in self._pf:
            return self._pf[pid]
        f = player_forms(name, self.arabic(pid), self.people.get(norm(name or ""), []))
        self._pf[pid] = f
        return f

    def add_aliases(self, extra):
        """More Arabic names per player ({player id: [name, ...]}, the learned ones: learn())."""
        for pid, ns in (extra or {}).items():
            have = list(self.player_aliases.get(str(pid)) or [])
            self.player_aliases[str(pid)] = have + [n for n in ns if n not in have]
        self._pf.clear()
        self._known = None

    def known_names(self):
        """-> (every word of every Arabic player name, {a full Arabic name's tokens: {player ids}})."""
        if getattr(self, "_known", None) is None:
            words, full = set(), {}
            pairs = [(pid, (d or {}).get("ar")) for pid, d in self.players_ar.items()] + \
                    list((self.fm.get("players") or {}).items()) + \
                    [(pid, n) for pid, ns in self.player_aliases.items() for n in ns or []]
            for pid, n in pairs:
                tt = tuple(toks(person_name(n) or ""))
                if tt:
                    words.update(tt)
                    full.setdefault(tt, set()).add(str(pid))
            for ns in self.people.values():
                for n in ns:
                    words.update(toks(n))
            self._known = (words, full)
        return self._known


# ------------------------------------------------------------------------------------------------ matches
def goals_of(md):
    """Goal events in the order they happened, with the wall-clock time before which each cannot have been scored."""
    out = []
    for e in md.get("events") or []:
        if e.get("type") not in ("goal", "penalty_goal", "own_goal") or not e.get("player") or not e["player"].get("id"):
            continue
        if (e["player"].get("name") or "") == "<TBD>":
            continue
        out.append(dict(e, lb=goal_time(md, e.get("minute"), e.get("added"))))
    out.sort(key=lambda e: (e["lb"] or datetime.max.replace(tzinfo=UTC)))
    return out


def goal_key(e):
    """The key the match page puts on the goal's row (data-goal-key, render.js / v3.js): the minute as shown, added time
    included («45+2»), then the scorer's id."""
    return f"{e.get('minute')}{'+' + str(e['added']) if e.get('added') else ''}-{(e.get('player') or {}).get('id') or 0}"


def goal_time(md, minute, added):
    """The earliest moment a goal at `minute` (+added) can have been scored, from the real half starts when FotMob has them."""
    try:
        m, a = int(minute), int(added or 0)
    except (TypeError, ValueError):
        return None
    P = md.get("periods") or {}
    k = ptime(md.get("kickoff_utc"))
    h1 = ptime(P.get("firstHalfStarted")) or k
    h2 = ptime(P.get("secondHalfStarted"))
    if not h1:
        return None
    if m <= 45:
        return h1 + timedelta(minutes=m - 1 + a)
    if m <= 90:
        return (h2 + timedelta(minutes=m - 46 + a)) if h2 else h1 + timedelta(minutes=m - 1 + 15 + a)
    e1 = ptime(P.get("firstExtraHalfStarted")) or ptime(P.get("extraTimeFirstHalfStarted"))
    if e1:
        return e1 + timedelta(minutes=m - 91 + a)
    return (h2 + timedelta(minutes=45 + 3 + m - 91 + a)) if h2 else h1 + timedelta(minutes=m - 1 + 20 + a)


def match_end(md):
    P = md.get("periods") or {}
    e = ptime(P.get("gameEnded")) or ptime(P.get("secondHalfEnded"))
    if e:
        return e
    if md.get("status") in DONE:
        k = ptime(md.get("kickoff_utc"))
        return k + timedelta(minutes=115) if k else None
    return None


def running_scores(md, goals):
    s = [(0, 0)]
    for g in goals:
        if g.get("score"):
            s.append((g["score"].get("home"), g["score"].get("away")))
    if md.get("score"):
        s.append((md["score"].get("home"), md["score"].get("away")))
    return s


def score_at(md, goals, t):
    """The score once every goal whose earliest time is before t counts (the goals' lb are lower bounds)."""
    sc = (0, 0)
    for g in goals:
        if g["lb"] and g["lb"] <= t and g.get("score"):
            sc = (g["score"].get("home"), g["score"].get("away"))
    return sc


def either(a, b):
    return a == b or a == (b[1], b[0])


def youth_age_of(md):
    for side in ("home", "away"):
        m = re.search(r"\bU-?(1[3-9]|2[0-3])\b", (md.get(side) or {}).get("name") or "")
        if m:
            return int(m.group(1))
    return None


def dates_ok(tx, md):
    k = ptime(md.get("kickoff_utc"))
    if not k:
        return True, None
    for s in tx.seasons:        # «2025/26»: the season must hold this match (a calendar-year league writes one year)
        lo, hi = datetime(s, 6, 1, tzinfo=UTC) - timedelta(days=60), datetime(s + 1, 7, 31, tzinfo=UTC)
        if not lo <= k <= hi:
            return False, f"season {s}/{(s + 1) % 100:02d}"
    for y in tx.years:
        if abs(y - k.year) > 1:
            return False, f"year {y}"
    days = {(k + timedelta(hours=h)).date() for h in (-12, 0, 4, 12)}
    for opts in tx.dates:
        ok = False
        for y, mo, d in opts:
            try:
                ok = ok or datetime(y, mo, d).date() in days
            except ValueError:
                pass
        if not ok:
            return False, "date"
    return True, None


# ------------------------------------------------------------------------------------------------ channels and videos
def channels(cfg):
    """Every YouTube channel media.py may read: the journal's `youtube:` block (clubs, leagues) and the `media:` block."""
    out = []
    for y in cfg.get("youtube") or []:
        kind = "club" if y.get("team") else "league" if y.get("comp") else "confed"
        out.append({"key": y["key"], "id": y["channel"], "name": y["name"], "lang": y.get("lang", "en"), "kind": y.get("kind", kind),
                    "team": int(y["team"]) if y.get("team") else None,
                    "comps": set(y.get("comps") or ([y["comp"]] if y.get("comp") else [])) or None, "journal": True})
    for y in ((cfg.get("media") or {}).get("youtube") or []):
        out.append({"key": y["key"], "id": y["channel"], "name": y["name"], "lang": y.get("lang", "ar"), "kind": y.get("kind", "broadcaster"),
                    "team": int(y["team"]) if y.get("team") else None, "comps": set(y.get("comps") or []) or None,
                    "home": {int(c) for c in y.get("home") or []} or None, "journal": False})
    return out


def feed_url(ch):
    return "https://www.youtube.com/feeds/videos.xml?channel_id=" + ch["id"]


def yt_id(url):
    m = re.search(r"(?:v=|/shorts/|youtu\.be/|/embed/)([\w-]{11})", url or "")
    return m.group(1) if m else None


def video_from_item(it, ch):
    vid = yt_id(it.get("url"))
    if not vid or not it.get("at"):
        return None
    return {"id": vid, "source": "youtube", "url": "https://www.youtube.com/watch?v=" + vid, "vertical": "/shorts/" in (it.get("url") or ""),
            "title": (it.get("title") or "")[:300], "desc": (it.get("desc") or "")[:300], "at": it["at"], "ch": ch["key"],
            "image": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"}


def fetch_feeds(chs, prefetched=None, workers=6):
    """-> ({channel key: [items]}, {key: error}). Prefetched items (news.run already read the journal's channels) are reused."""
    got, errs, todo = {}, {}, []
    for ch in chs:
        if prefetched and ch["key"] in prefetched:
            got[ch["key"]] = prefetched[ch["key"]]
        else:
            todo.append(ch)

    def one(ch):
        src = {"key": ch["key"], "kind": "youtube", "lang": ch["lang"], "tier": "official", "name": ch["name"], "url": feed_url(ch)}
        return ch["key"], RD.read_source(src)

    with CF.ThreadPoolExecutor(max_workers=workers) as ex:
        for key, (items, err) in ex.map(one, todo):
            got[key] = items
            if err:
                errs[key] = err
    return got, errs


def x_videos(box, accounts):
    """The official accounts' posts that carry a video (news/xreader.js marks them `video`), as videos."""
    names = {a["handle"].lower(): a for a in accounts or []}
    out = []
    for p in (box or {}).get("items") or []:
        a = names.get((p.get("handle") or "").lower())
        if not a or a.get("tier") != "official" or not p.get("video") or not p.get("at"):
            continue
        out.append({"id": "x" + str(p["id"]), "source": "x", "url": p["url"], "vertical": False, "title": (p.get("text") or "")[:300],
                    "desc": "", "at": ptime(p["at"]) and iso(ptime(p["at"])), "ch": "x_" + a["handle"].lower(), "image": p.get("image"),
                    "made": video_made(p.get("image"))})
    return out


def video_made(image):
    """When X got the video, from the id in its thumbnail's address (a snowflake: ms since 2010-11-04 01:42:54.657 UTC).
    Al Ain's goal posts carry an animation uploaded once in August and posted again for every goal (owner 2026-11-19:
    «يرسل صورة متحركة مصورة مسبقاً»): a video made before the goal does not show it. None for a custom thumbnail."""
    m = re.search(r"/(?:amplify_video_thumb|ext_tw_video_thumb|tweet_video_thumb)/(\d{15,20})/", image or "")
    return iso(datetime.fromtimestamp(((int(m.group(1)) >> 22) + 1288834974657) / 1000, UTC)) if m else None


def clean_title(title, ch):
    """The title without the channel's own hashtags (x_channels `drop_tags`)."""
    for tag in (ch or {}).get("drop_tags") or ():
        title = re.sub("[\u2066-\u2069\u200e\u200f]*" + re.escape(tag) + r"(?!\w)[\u2066-\u2069]*", " ", title or "")
    return title


def x_channels(accounts):
    """The official X accounts as channels. A broadcaster's (`kind: broadcaster`, 2026-10-07) is held to its competitions
    (`comps: [...]`) like its YouTube channel: a clip of a match outside them is not its."""
    return [{"key": "x_" + a["handle"].lower(), "id": a["handle"], "name": a.get("name") or a["handle"], "lang": a.get("lang", "en"),
             "kind": a.get("kind") or ("club" if a.get("team") else "league" if a.get("comp") or a.get("comps") else "confed"),
             "team": int(a["team"]) if a.get("team") else None,
             "comps": {int(c) for c in (a.get("comps") or ([a["comp"]] if a.get("comp") else []))} or None, "journal": True, "platform": "x",
             # its own hashtags («#الشارقة_الرياضية», Kuwait's «#الكويت #الرياضية …» on every post) name no side (2026-11-20)
             "drop_tags": ["#" + (a.get("name") or a["handle"]).replace(" ", "_")] + list(a.get("drop_tags") or [])}
            for a in accounts or [] if a.get("tier") == "official"]


# ------------------------------------------------------------------------------------------------ matching
class Ctx:
    """The matches of the window, their names and goals, indexed by the first token of every name form."""

    def __init__(self, matches, names):
        self.matches = {m["id"]: m for m in matches}
        self.names = names
        self.index = {}            # first token -> [(form tuple, ("team"|"player", id, match id or None), strength)]
        self.goals = {}            # match id -> goal events (with lb)
        self.youth = {}
        self.scorers = {}          # player id -> [(match id, goal)]
        self.iso = {}              # a national team's country code -> its team id (flags: «🇯🇴 🆚 🇸🇾»)
        for m in matches:
            nat = m.get("comp") in names.national_comps
            for side in ("home", "away"):
                t = m.get(side) or {}
                for form, st in names.team(t, nat).items():
                    self.index.setdefault(form[0], []).append((form, ("team", t.get("id")), st))
                if nat and names.iso_of(t):
                    self.iso.setdefault(names.iso_of(t), set()).add(t.get("id"))
            gs = goals_of(m)
            self.goals[m["id"]] = gs
            self.youth[m["id"]] = youth_age_of(m)
            surn = {}
            for g in gs:
                p = g["player"]
                for form, st in names.player(p["id"], p.get("name")).items():
                    surn.setdefault(form, set()).add(p["id"])
            for g in gs:
                p = g["player"]
                self.scorers.setdefault(p["id"], []).append((m["id"], g))
            for form, pids in surn.items():   # a surname two scorers of the match share names neither
                for pid in pids:
                    st = self.names.player(pid, None).get(form, 0)
                    if len(pids) > 1 and len(form) == 1:
                        continue
                    self.index.setdefault(form[0], []).append((form, ("player", pid), st))
            # the same Arabic names spelt loosely (loose()): a whole name names the player as a surname does (2), one word
            # spelt loosely only helps (1); a loose form two scorers of the match share names neither
            lsurn = {}
            for form, pids in surn.items():
                parts = [sorted(loose(x)) for x in form]
                if all(parts):
                    for combo in itertools.islice(itertools.product(*parts), 64):
                        lsurn.setdefault(combo, set()).update(pids)
            for form, pids in lsurn.items():
                if len(pids) == 1:
                    # («كانقا» for «كانغا», Thmanyah 2026-10-18: a long one-word name spelt loosely names him too)
                    self.index.setdefault(form[0], []).append((form, ("player", next(iter(pids))), 2 if len(form) > 1 or len(form[0]) >= 6 else 1))
        for k in self.index:     # one entry per (form, entity)
            seen, lst = set(), []
            for f in self.index[k]:
                if (f[0], f[1]) not in seen:
                    seen.add((f[0], f[1])); lst.append(f)
            self.index[k] = lst

    def mentions(self, al, flags=(), spans=None):
        """Longest forms first, spans never overlap; one span may name several entities (they are told apart later).
        Two flags joined by «🆚»/vs name two national teams. `spans` (a list) receives (start, end, kind, id)."""
        found = []
        for i in range(len(al)):
            for a in al[i]:
                for form, ent, st in self.index.get(a, ()):
                    n = len(form)
                    if i + n <= len(al) and all(form[j] in al[i + j] for j in range(1, n)):
                        found.append((i, i + n, ent, st))
        found.sort(key=lambda f: (-(f[1] - f[0]), f[0]))
        used, taken, out = set(), set(), []
        for s, e, ent, st in found:
            if (s, e) in taken or not (set(range(s, e)) & used):
                out.append((s, e, ent, st)); used |= set(range(s, e)); taken.add((s, e))
        teams, players = {}, {}
        for s, e, (k, i), st in out:
            d = teams if k == "team" else players
            d[i] = max(d.get(i, 0), st)
            if spans is not None:
                spans.append((s, e, k, i))
        for a, b in flags:
            for iso in (a, b):
                for tid in self.iso.get(iso, ()):
                    teams[tid] = max(teams.get(tid, 0), 2)
        return teams, players


def check_highlights(v, ch, tx, md, gs, teams, youth_m, t_pub):
    """-> (conf, None) or (None, reason) for one video and one match."""
    h, a = md["home"]["id"], md["away"]["id"]
    own = ch.get("team")
    sh, sa = teams.get(h, 0), teams.get(a, 0)
    if own in (h, a):                     # the club's or federation's own channel may name only the opponent
        sh, sa = (max(sh, 1), sa) if own == h else (sh, max(sa, 1))
    if not (sh and sa):
        return None, "teams"
    # two short or shared names («الجزيرة ضد الوحدة», «ROMA-INTER») are enough on the competition's or the club's own channel,
    # and in a broadcaster's home competitions (`home`: Abu Dhabi Sports' YouTube also carries other leagues and friendlies)
    scoped = own in (h, a) or bool(ch.get("comps") and md.get("comp") in ch["comps"]) or md.get("comp") in (ch.get("home") or ())
    if max(sh, sa) < 2 and not scoped:
        return None, "weak names"
    if ch.get("comps") and md.get("comp") not in ch["comps"] and own not in (h, a):
        return None, "not this channel's competition"
    k = ptime(md.get("kickoff_utc"))
    if not k or t_pub < k + timedelta(minutes=40):
        return None, "before the match"
    made = ptime(v.get("made"))
    if made and made < k:
        return None, "video made before the match"
    if t_pub > k + timedelta(hours=FOLLOW_H):
        return None, "too late"
    # a summary comes out after the final whistle, or at half-time (the first half's); anything out while the ball is in
    # play is something else (last season's meeting posted as a reminder has this match's score one time in a thousand)
    P, end = md.get("periods") or {}, match_end(md)
    ht0 = ptime(P.get("firstHalfEnded")) or k + timedelta(minutes=47)
    ht1 = ptime(P.get("secondHalfStarted")) or k + timedelta(minutes=65)
    if not (end and t_pub >= end - timedelta(minutes=10)) and not (ht0 - timedelta(minutes=2) <= t_pub <= ht1 + timedelta(minutes=20)):
        return None, "out while the match was being played"
    ok, why = dates_ok(tx, md)
    if not ok:
        return None, why
    ya = youth_m
    if tx.youth and not ya:
        return None, "youth: " + tx.youth
    if tx.youth_age and tx.youth_age != ya:
        return None, f"U{tx.youth_age}"
    rs = running_scores(md, gs)
    final = (md["score"]["home"], md["score"]["away"]) if md.get("score") else None
    now_sc = score_at(md, gs, t_pub)
    conf = 60
    scores = tx.scores or tx.result_scores
    if scores:
        if not all(any(either(s, r) for r in rs) for s in scores):
            return None, "a score this match never had"
        if not any(either(s, now_sc) or (final and either(s, final)) for s in scores):
            return None, "not the score at the time"
        conf += 15
    if tx.old:
        end = match_end(md)
        if not (tx.scores and final and any(either(s, final) for s in tx.scores) and end and t_pub <= end + timedelta(hours=24)):
            return None, "old/compilation: " + tx.old
    if own in (h, a) or (ch.get("comps") and md.get("comp") in ch["comps"]):
        conf += 10
    end = match_end(md)
    if end and end - timedelta(minutes=10) <= t_pub <= end + timedelta(hours=12):
        conf += 10
    if min(sh, sa) >= 2:
        conf += 5
    return conf, None


def known_until(md):
    """Until when the match file's goal list is complete: for ever once it was read after the final whistle, else the time
    it was read (a clip out during a live match waits for a file read 10 min later, so its goal is already in it)."""
    if md.get("_fstatus") in DONE or not md.get("_fetched"):
        return datetime.max.replace(tzinfo=UTC)
    return ptime(md["_fetched"]) or datetime.min.replace(tzinfo=UTC)


def check_goal(v, ch, tx, md, g, gs, teams, players, t_pub, unnamed=False, side_count=False):
    """side_count: a goal number is the scoring side's, never the match's («الصقر … يسجل الهدف الثالث … عن طريق دينيس» is Al Saqer's
    third, not the match's third that Al Bukayriyah scored, 2026-11-20): for a post that names none of the scorers."""
    h, a = md["home"]["id"], md["away"]["id"]
    own = ch.get("team")
    pid = g["player"]["id"]
    pst = 3 if unnamed else players.get(pid, 0)
    if pst < 2:
        return None, "scorer not named"
    if t_pub + timedelta(minutes=10) > known_until(md):
        return None, "the match file may not have that goal yet"
    named = teams.get(h, 0) or teams.get(a, 0)
    linked = own in (h, a) or named or (ch.get("comps") and md.get("comp") in ch["comps"])
    if not linked:
        return None, "not tied to the match"
    if own and own not in (h, a) and not named:
        return None, "another team's channel"
    if ch.get("comps") and md.get("comp") not in ch["comps"] and own not in (h, a):
        return None, "not this channel's competition"
    lb = g.get("lb")
    if not lb or t_pub < lb - timedelta(minutes=2):
        return None, "before the goal"
    made = ptime(v.get("made"))
    if made and made < lb - timedelta(minutes=2):
        return None, "video made before the goal (a ready-made animation)"
    end = match_end(md) or (lb + timedelta(hours=2))
    if t_pub > end + timedelta(hours=36):
        return None, "too late"
    if not (own in (h, a) or named) and t_pub > lb + timedelta(hours=6):
        return None, "competition channel, long after the goal"
    ok, why = dates_ok(tx, md)
    if not ok:
        return None, why
    # penalty words on a goal FotMob has as an ordinary one tell a player's goals apart only when nothing else does: «ابراهيم كميل
    # يسجل الهدف السابع لنادي الكويت من علامة الجزاء» is the seventh whatever FotMob's type (checked after the number, below)
    pen_unsure = tx.pen and g["type"] != "penalty_goal"
    if tx.fk and g["type"] == "penalty_goal":
        return None, "free kick words, a penalty"
    if tx.own and g["type"] != "own_goal":
        return None, "own-goal words"
    # «زياد الصحفي … مسجّلًا الثاني» is his goal for Al-Fayha, not his own goal for Al-Faisaly earlier (Thmanyah 2026-10-31)
    if g["type"] == "own_goal" and not tx.own and not unnamed:
        return None, "his own goal, and no own-goal words"
    conf = 55 + (10 if unnamed else 15 if pst >= 3 else 5)
    if named:
        conf += 10
    if own in (h, a):
        conf += 10
    after = (g["score"]["home"], g["score"]["away"]) if g.get("score") else None
    if tx.scores:
        if not after or not any(either(s, after) for s in tx.scores):
            return None, "score is not this goal's"
        conf += 10
    if tx.minutes:
        if not any(abs(mm - int(g.get("minute") or 0)) <= 1 for mm, ad in tx.minutes):
            return None, "minute is not this goal's"
        conf += 10
    if tx.eq:
        if not after or after[0] != after[1]:
            return None, "equaliser words, the score is not level"
        conf += 5
    if tx.ord_clash:
        return None, "two goal numbers in the title"
    if tx.ordinal and after:
        side = g.get("team")                    # the side the goal counts for (FotMob credits an own goal to the side it helps)
        mine = after[0] if side == "home" else after[1] if side == "away" else None
        if tx.ordinal not in ((mine,) if side_count else (mine, after[0] + after[1])):
            return None, f"goal number {tx.ordinal} words"
        conf += 5
    if pen_unsure and not (tx.scores or tx.minutes or tx.ordinal):
        return None, "penalty words, not a penalty"
    if t_pub <= lb + timedelta(minutes=45):
        conf += 5
    return conf, None


def only_goal(ctx, v, ch, tx, teams, spans, t_pub, note):
    """A clip that names no scorer («GOAL FOR PERU! Mexico vs Peru», «¡GOOL DE MÉXICO!») is the match's goal only when it
    says which side scored, that side has exactly one goal the clip can show (scored before it came out, the next goal
    of the match not yet possible), and the match is named. -> [(conf, match id, goal)] or []."""
    if not tx.goal_at:
        return []
    # the side right after the goal word: «goal [for] <team>», «هدف [لمنتخب] <team>»
    side_ids = set()
    for i in tx.goal_at:
        j, linked = i + 1, False
        while j < len(tx.al) and tx.al[j] & (LINK | ARTICLE):
            linked = linked or bool(tx.al[j] & LINK)
            j += 1
        if linked:     # the team's span may start on the link word itself («لمنتخب السعودية» is a name form too)
            side_ids |= {tid for s, e, k, tid in spans if k == "team" and i < s <= j}
    if not side_ids:
        return []
    out = []
    for mid, md in ctx.matches.items():
        h, a = md["home"]["id"], md["away"]["id"]
        own = ch.get("team")
        if not ((h in teams or own == h) and (a in teams or own == a)) or max(teams.get(h, 0), teams.get(a, 0)) < 2:
            continue
        scorer_side = [s for s, tid in (("home", h), ("away", a)) if tid in side_ids]
        if len(scorer_side) != 1:
            continue
        gs = [g for g in ctx.goals[mid] if g.get("lb")]
        mine = [g for g in gs if g.get("team") == scorer_side[0]]
        shown = [g for g in mine if g["lb"] <= t_pub + timedelta(minutes=2)]
        if len(shown) != 1 or shown[0]["type"] == "own_goal":    # an own goal's side is the one it helps: not trusted here
            note(v, mid, "goal (unnamed)", f"{len(shown)} goals of that side before it came out"); continue
        g = shown[0]
        if t_pub > g["lb"] + timedelta(hours=6):
            note(v, mid, "goal (unnamed)", "long after the goal"); continue
        conf, why = check_goal(v, ch, tx, md, g, ctx.goals[mid], teams, {}, t_pub, unnamed=True)
        note(v, mid, f"goal (unnamed) {g.get('minute')}' {g['player'].get('name')}", conf if conf else why)
        if conf and conf >= 70:
            out.append((conf, mid, g))
    return out if len({o[1] for o in out}) == 1 else []


def club_minute_goal(ctx, v, ch, tx, teams, players, t_pub, note):
    """A club's own clip that gives the minute is its side's goal of that minute even when the name it uses is not one we
    know («د43: ماركو ماياااا …» for FotMob's Marcos André, Al Ain 2026-11-19): the club's (or federation's) channel, one minute
    in the title, exactly one goal of the club at that minute (±1; the added time too when the title gives it), and no other
    scorer of the match named. The usual checks follow (timing, the video's age, score and number words).
    -> [(conf, match id, goal)] or []."""
    own = ch.get("team")
    mins = set(tx.minutes)
    if not own or len({mm for mm, _ in mins}) != 1:
        return []
    mm, ad = max(mins, key=lambda x: x[1])
    out = []
    for mid, md in ctx.matches.items():
        side = "home" if md["home"]["id"] == own else "away" if md["away"]["id"] == own else None
        if not side:
            continue
        gs = [g for g in ctx.goals[mid] if g.get("team") == side and abs(int(g.get("minute") or 0) - mm) <= 1
              and (not ad or abs(int(g.get("added") or 0) - ad) <= 1)]
        if len(gs) != 1:
            if gs:
                note(v, mid, "goal (club, minute)", f"{len(gs)} goals of the club at {mm}'")
            continue
        g = gs[0]
        others = {p for p, st in players.items() if st >= 2 and p != g["player"]["id"]} & {x["player"]["id"] for x in ctx.goals[mid]}
        if others:
            note(v, mid, "goal (club, minute)", "names another scorer"); continue
        conf, why = check_goal(v, ch, tx, md, g, ctx.goals[mid], teams, {}, t_pub, unnamed=True)
        note(v, mid, f"goal (club, minute {mm}') {g['player'].get('name')}", conf if conf else why)
        if conf and conf >= 70:
            out.append((conf, mid, g))
    return out if len({o[1] for o in out}) == 1 else []


def youth_is_team(tx, spans):
    """«… يسجل الهدف الأول للشباب» is Kuwait's Al-Shabab (2026-11-20; Saudi Arabia's too): a youth word of the title that is
    inside a side's name there (`spans` from Ctx.mentions) is no youth word."""
    p = next((p for p in YOUTH if " ".join(p) == tx.youth), None)
    if not p:
        return False
    at = [i for i in range(len(tx.al) - len(p) + 1) if all(p[j] in tx.al[i + j] for j in range(len(p)))]
    return bool(at) and all(any(s <= i and i + len(p) <= e for s, e, k, _ in spans if k == "team") for i in at)


def classify(tx, ch=None):
    if tx.neg or tx.women:
        return None
    if tx.hl:
        return "hl"
    if tx.goal:
        return "goal"
    # a rights holder's or league's YouTube upload named by the result alone: the match's highlights, the same evening (Abu
    # Dhabi Sports, 2026-11-19; the league's own «ملخص وأهداف» came 3-5 days later). Not on X, where such a post is one goal.
    if tx.result_head and ch and ch.get("platform") != "x" and ch.get("kind") in ("broadcaster", "league"):
        return "hl"
    return None


def result_title(ctx, tx):
    """The title's head is two teams' names around one score and nothing else («العين 2 - 1 الظفرة», not «مدرب العين بعد
    الفوز 2-1 على الظفرة»)."""
    tt, sp = tx.result_head or [], []
    ctx.mentions(alts(tt), (), sp)
    names = {(s, e) for s, e, k, _ in sp if k == "team"}
    rest = [t for i, t in enumerate(tt) if not any(s <= i < e for s, e in names)]
    return len(names) == 2 and len(rest) == 2 and all(t.isdigit() for t in rest)


def attach(videos, matches, names, chmap, trace=None, blocked=()):
    """-> {match id: {"highlights": [(video, conf)], "goals": {key: [(video, conf)]}}}. `trace` (a list) collects every
    decision for --explain and the tests."""
    ctx = Ctx(matches, names)
    out = {}

    def note(v, mid, what, res):
        if trace is not None:
            trace.append({"video": v["id"], "title": v["title"], "ch": v["ch"], "match": mid, "what": what, "result": res})

    for v in videos:
        if v["id"] in blocked:
            continue
        ch = chmap.get(v["ch"])
        t_pub = ptime(v.get("at"))
        if not ch or not t_pub:
            continue
        tx = Text(clean_title(v["title"], ch), v.get("desc"), ch.get("lang", "en"))
        kind = classify(tx, ch)
        if not kind:
            if trace is not None and (tx.hl or tx.goal):
                note(v, None, "skip", tx.neg or tx.women)
            continue
        if kind == "hl" and not tx.hl and not result_title(ctx, tx):
            if trace is not None and tx.scores:
                note(v, None, "skip", "a score with more than the two teams' names")
            continue
        spans = []
        teams, players = ctx.mentions(tx.al, tx.flags if kind == "hl" else (), spans)
        # a broadcaster's or league's post of the result in words that names no scorer, «الكوكب المراكشي يحقق الفوز على الوداد
        # الرياضي بهدفين مقابل واحد» (Arryadia on X): the match's video, held to that score and to the final whistle
        # (only the final score, after the final whistle: «غلطة سراي يتقدم على ليل بثلاثة أهداف لهدفين» is one goal, mid-match)
        in_words = kind == "goal" and tx.result_scores and not tx.minutes and ch.get("kind") in ("broadcaster", "league") \
            and not any(st >= 2 for st in players.values())
        if in_words:
            kind = "hl"
        if kind == "hl":
            cands = []
            for mid, md in ctx.matches.items():
                h, a = md["home"]["id"], md["away"]["id"]
                if not ((h in teams or ch.get("team") == h) and (a in teams or ch.get("team") == a)):
                    continue
                conf, why = check_highlights(v, ch, tx, md, ctx.goals[mid], teams, ctx.youth[mid], t_pub)
                if conf and in_words:
                    end, final = match_end(md), (md.get("score") or {})
                    if not (end and t_pub >= end - timedelta(minutes=10)) or \
                            not any(either(s, (final.get("home"), final.get("away"))) for s in tx.result_scores):
                        conf, why = None, "a result in words that is not the final one"
                note(v, mid, "highlights", conf if conf else why)
                if conf and conf >= 70:
                    cands.append((conf, -abs((t_pub - (match_end(md) or t_pub)).total_seconds()), mid))
            if cands:
                cands.sort(reverse=True)
                if len(cands) > 1 and cands[0][:1] == cands[1][:1] and cands[0][2] != cands[1][2]:
                    note(v, None, "highlights", "ambiguous: " + ",".join(str(c[2]) for c in cands[:3]))
                    continue
                out.setdefault(cands[0][2], {"highlights": [], "goals": {}})["highlights"].append((v, cands[0][0]))
            continue
        # a goal clip
        youth = tx.youth if not youth_is_team(tx, spans) else None
        if tx.neg_goal or tx.old or youth or tx.hl:
            if trace is not None and players:
                note(v, None, "goal", "no: " + str(tx.neg_goal or tx.old or youth))
            continue
        hits = []
        for pid in players:
            for mid, g in ctx.scorers.get(pid, []):
                md = ctx.matches[mid]
                conf, why = check_goal(v, ch, tx, md, g, ctx.goals[mid], teams, players, t_pub)
                note(v, mid, f"goal {g.get('minute')}' {g['player'].get('name')}", conf if conf else why)
                if conf and conf >= 70:
                    hits.append((conf, mid, g))
        if not hits and not players:
            hits = only_goal(ctx, v, ch, tx, teams, spans, t_pub, note)
        if not hits:
            hits = club_minute_goal(ctx, v, ch, tx, teams, players, t_pub, note)
        # a broadcaster's or league's post that names none of the scorers (another spelling, FotMob's own goal for «خيمينيز يسجل
        # التعادل», no name at all: «هدف عكسي يعيد العين إلى نقطة التعادل») but whose minute, goal number, equaliser or own-goal
        # words, with the side and the time, fit exactly one goal (pinned_goal); a score alone is not enough (2026-11-20, the
        # UAE goals of the month with no clip)
        if not hits and ch.get("kind") in ("broadcaster", "league") and (tx.minutes or tx.ordinal or tx.eq or tx.own) \
                and not tx.plural:                  # «ثلاثية مقابل هدف … شاهد أهداف المواجهة» is all of them
            pin = pinned_goal(ctx, v, ch, tx, teams, players, t_pub)
            # tied to the match: both sides named, or one with the minute and the score or number (Kuwait's post of a cup goal
            # named one side of a league match and fitted its first goal, 2026-11-20)
            if pin:
                md_ = ctx.matches[pin[0]]
                named_sides = (md_["home"]["id"] in teams) + (md_["away"]["id"] in teams)
                if not (named_sides == 2 or (named_sides == 1 and tx.minutes and (tx.scores or tx.ordinal))):
                    note(v, pin[0], "goal (no scorer named)", "one side named and no minute: not tied to the match")
                    pin = None
            if pin:
                mid_, g_ = pin
                conf, why = check_goal(v, ch, tx, ctx.matches[mid_], g_, ctx.goals[mid_], teams, {}, t_pub, unnamed=True, side_count=True)
                note(v, mid_, f"goal (no scorer named) {g_.get('minute')}' {g_['player'].get('name')}", conf if conf else why)
                if conf and conf >= 70:
                    hits = [(conf, mid_, g_)]
        if not hits:
            continue
        mids = {h[1] for h in hits}
        if len(mids) > 1:
            note(v, None, "goal", "two matches: " + ",".join(str(m) for m in mids)); continue
        mid = hits[0][1]
        pids = {h[2]["player"]["id"] for h in hits}
        if len(pids) > 1:
            note(v, mid, "goal", "two scorers named"); continue
        # «A GOAL FEST at the Bernabéu! MBAPPÉ, ARDA GÜLER and DIOMANDE shine | Real Madrid 4-1 Leipzig» passed for the goal
        # that made it 4-1 alone (2026-11-19): a title naming two more of the match's scorers is the match's goals
        scorers = {g["player"]["id"] for g in ctx.goals[mid]}
        if len({p for p, st in players.items() if st >= 2 and p in scorers and p not in pids}) >= 2:
            note(v, mid, "goal", "names the match's other scorers: its goals, not this one"); continue
        if len(hits) > 1 and len(pids) == 1:
            # the side's number before the match's («يسجّل السادس للشباب»: the 66' made it 5-1, six in all), then his own count
            # («يسجّل هدفه الثاني في المواجهة») (Thmanyah 2026-10-19/30)
            if tx.ordinal:
                own_n = [h for h in hits if (h[2]["score"]["home"] if h[2].get("team") == "home" else h[2]["score"]["away"]) == tx.ordinal]
                if len(own_n) == 1:
                    hits = own_n
            if len(hits) > 1 and tx.his_n:
                his = sorted((g for g in ctx.goals[mid] if g["player"]["id"] in pids and g["type"] != "own_goal" and g.get("lb")),
                             key=lambda g: g["lb"])
                pick = [h for h in hits if len(his) >= tx.his_n and h[2] is his[tx.his_n - 1]]
                if pick:
                    hits = pick
        if len(hits) > 1:
            # one player's goals that were all scored before the clip came out (a later one fails the timing check), and neither
            # score nor minute in the title chose one: a brace/hat-trick clip shows them all, any other clip is left out
            if not tx.many:
                note(v, mid, "goal", "which of his goals?"); continue
        elif tx.plural and not tx.many:
            note(v, mid, "goal", "goals, one scored"); continue
        for conf, mid_, g in hits:
            key = goal_key(g)
            out.setdefault(mid_, {"highlights": [], "goals": {}})["goals"].setdefault(key, []).append((v, conf))
    return out


# ------------------------------------------------------------------------------------------------ learned names
# Abu Dhabi Sports and Dubai Sports wrote Serginho's 62' against Hatta «سيرجيو بيريرا» and Hugo's own goal «هوجو نيتو» (2026-11-19);
# we hold «سيرجينيو» and «هوغو», and the graph's names did not have theirs either. A post that names none of the match's scorers but
# whose score, minute or goal number fits exactly one goal is about that goal; the name it gives is then that scorer's when
#   (a) two channels wrote the same one,
#   (b) one of its words is the scorer's own spelt another way (loose()), or
#   (c) its letters are those of the scorer's Latin name (skeleton_ar / skeleton_lat): «عبدالرحمن كوكو» for FotMob's
#       «Abdelrahman Kuku», who has no Arabic name of ours (Kuwait, 2026-11-20; two in three of Iraq's scorers had none).
# For (a) and (b) only words that are part of some player's name in the dictionary count; for all three the sides' names and the
# name after a pass («بعرضية من …») never do, and a full name the dictionary holds for another player is never learnt.
ASSIST_TOK = {toks(w)[0] for w in ["تمريرة", "بتمريرة", "صناعة", "بصناعة", "عرضية", "بعرضية", "صنع", "يصنع", "assist", "assisted",
                                    "pass", "cross"]}
NAME_STOP = {t for ps in [GOAL_WORDS, HL_WORDS, EQ_WORDS, PEN_WORDS, OWN_WORDS, FK_WORDS, PLURAL_GOALS, NEG_GOAL, NEG_ALWAYS]
             + list(ORD_WORDS.values()) for p in ps for t in p} | set(GOAL_TOK) | set(ORD_TOK) | set(BREAK_ORD) | \
            {t for w in ["إلى", "ضد", "أمام", "مرمى", "شباك", "الدوري", "دوري", "النتيجة", "نتيجة", "الفريق", "نادي", "منتخب",
                         "لاعب", "اللاعب", "نجم", "النجم", "قائد", "المباراة", "مباراة", "اللقاء", "لقاء", "رائع", "رائعة", "جميل",
                         "عالمي", "عالمية", "ويضاعف", "يضاعف", "يقلص", "يعادل", "يحرز", "يسجل", "شاهد", "بتوقيع", "توقيع", "يهز",
                         "منافسات", "بطولة", "الممتاز", "للموسم", "الرياضي", "الموسم", "نجوم", "القاتل", "مجددا", "اليوم"]
             for t in toks(w)}

# the letters a name keeps in either script (vowels, «ع» and hamza go; ج/غ/g/j are one letter, so are ك/ق/k/q/c, س/ص/ش/s)
AR_SKEL = {"ب": "b", "پ": "b", "ت": "t", "ث": "t", "ط": "t", "ج": "g", "چ": "g", "گ": "g", "غ": "g", "ح": "h", "ه": "h", "ة": "h",
           "خ": "k", "ك": "k", "ک": "k", "ق": "k", "د": "d", "ذ": "d", "ض": "d", "ر": "r", "ز": "z", "ظ": "z", "س": "s", "ش": "s",
           "ص": "s", "ف": "f", "ڤ": "f", "ل": "l", "م": "m", "ن": "n"}
LAT_SKEL = str.maketrans({"q": "k", "c": "k", "j": "g", "v": "f", "p": "b", "w": None, "y": None, "a": None, "e": None, "i": None,
                          "o": None, "u": None})
AR_LETTERS = re.compile("[ء-غف-يپچڤکگ]+")


def _squeeze(s):
    return re.sub(r"(.)\1+", r"\1", s)


def skeleton_ar(s):
    out = ""
    for w in AR_LETTERS.findall(s or ""):
        if w.startswith("ال") and len(w) > 4:
            w = w[2:]
        sk = "".join(AR_SKEL.get(c, "") for c in w)
        out += sk[:-1] if sk.endswith("h") and len(sk) > 1 else sk
    return _squeeze(out)


def skeleton_lat(s, ch="k"):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    out = ""
    for w in re.findall(r"[a-z]+", s):
        if w in ("al", "el", "ul"):
            continue
        for a, b in (("kh", "k"), ("sh", "s"), ("ch", ch), ("th", "t"), ("dh", "d"), ("gh", "g"), ("ph", "f"), ("ck", "k"), ("qu", "k"),
                     ("x", "ks")):
            w = w.replace(a, b)
        sk = re.sub(r"c(?=[eiy])", "s", w).translate(LAT_SKEL)
        out += sk[:-1] if sk.endswith("h") and len(sk) > 1 else sk
    return _squeeze(out)


def _one_edit(a, b):
    if abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    return a[i + 1:] == b[i + 1:] or a[i + 1:] == b[i:] or a[i:] == b[i + 1:]


def letters_match(ar, latin):
    a = skeleton_ar(ar)
    if len(a) < 3:
        return False
    for ch in ("k", "s"):                         # «Michael» is «مايكل», «Achraf» «أشرف»
        b = skeleton_lat(latin, ch)
        if a == b or (min(len(a), len(b)) >= 5 and _one_edit(a, b)):
            return True
    return False


def latin_names(latin):
    """The Latin name, and its last two or three words («Mohammed Jawad Sharhan» -> «Jawad Sharhan»)."""
    lt = [w for w in re.findall(r"[^\W\d_]+", latin or "") if w.lower() not in ("al", "el")]
    return {" ".join(lt)} | {" ".join(lt[-k:]) for k in (2, 3) if len(lt) > k}


def name_runs(title, words, side_toks, strict=True):
    """-> [(token tuple, the words as written)] of the title (its hashtags left out), never a side's name nor right after a pass
    («بعرضية من جواو سيلفا»). strict: 2-3 words in a row that are all words of players' names; else every 1-3 words in a row
    that are not the title's other words (NAME_STOP), for letters_match() to judge."""
    raw = unicodedata.normalize("NFKC", BIDI.sub("", (title or "").translate(AR_DIGITS)))
    raw = re.sub(r"#[^\s#]+", " ", raw)
    tt = toks(raw)
    side = [bool(a & side_toks) for a in alts(tt)]
    ok = [t not in NAME_STOP and not side[i] and len(t) >= (3 if strict else 2) and AR_LETTERS.fullmatch(t) is not None
          and (t in words or not strict) for i, t in enumerate(tt)]
    runs, i = [], 0
    while i < len(tt):
        if not ok[i]:
            i += 1; continue
        j = i
        while j < len(tt) and ok[j]:
            j += 1
        if strict:
            if 2 <= j - i <= 3 and not (set(tt[max(0, i - 2):i]) & ASSIST_TOK):
                runs.append(tuple(tt[i:j]))
        else:
            runs += [tuple(tt[a:b]) for a in range(i, j) for b in range(a + 1, min(a + 3, j) + 1)
                     if not (set(tt[max(0, a - 2):a]) & ASSIST_TOK)]
        i = j
    ws = raw.split()
    out = []
    for r in runs:
        surf = next((" ".join(ws[a:b]) for a in range(len(ws)) for b in range(a + 1, min(a + 6, len(ws)) + 1)
                     if tuple(toks(" ".join(ws[a:b]))) == r), " ".join(r))
        out.append((r, re.sub(r"^\W+|\W+$", "", surf)))
    return out


def pinned_goal(ctx, v, ch, tx, teams, players, t_pub):
    """-> (match id, goal) when the post names none of the scorers of the matches it is tied to (a side named, or a side's own
    channel) and exactly one goal of them passes the checks a nameless clip has to pass; a scorer's name too short to name him
    alone («هوجو» for «هوغو») leaves only his goals."""
    hits = []
    for mid, md in ctx.matches.items():
        h, a = md["home"]["id"], md["away"]["id"]
        if not (h in teams or a in teams or ch.get("team") in (h, a)):
            continue
        # only the matches the post can be about: out after kickoff and within 36 h of the end («أحمد الحمادي» for Khorfakkan's 87'
        # also named Al Dhafra's Mohammed Al Hammadi, a scorer a month later, and that match held the post back, 2026-11-20)
        k, end = ptime(md.get("kickoff_utc")), match_end(md)
        if not k or t_pub < k or (end and t_pub > end + timedelta(hours=36)):
            continue
        gs = ctx.goals[mid]
        scorers = {g["player"]["id"] for g in gs}
        if any(st >= 2 for p, st in players.items() if p in scorers):
            return None
        weak = {p for p in players if p in scorers}
        for g in gs:
            if not g.get("lb") or (weak and g["player"]["id"] not in weak):
                continue
            conf, _ = check_goal(v, ch, tx, md, g, gs, teams, {}, t_pub, unnamed=True, side_count=True)
            if conf and conf >= 70:
                hits.append((mid, g))
    return hits[0] if len(hits) == 1 else None


def learn(videos, matches, names, chmap, blocked=()):
    """-> {player id: {name as written: {"n": posts, "chs": channels, "posts": ids, "match", "goal", "at"}}}, names not held yet."""
    ctx = Ctx(matches, names)
    words, full = names.known_names()
    groups = {}
    for v in videos:
        ch = chmap.get(v["ch"])
        t_pub = ptime(v.get("at"))
        if v["id"] in blocked or not ch or not t_pub:
            continue
        tx = Text(clean_title(v["title"], ch), v.get("desc"), ch.get("lang", "en"))
        if classify(tx, ch) != "goal" or tx.neg_goal or tx.old or tx.hl or tx.plural:
            continue
        if not (tx.scores or tx.minutes or tx.ordinal or tx.eq):
            continue
        spans = []
        teams, players = ctx.mentions(tx.al, (), spans)
        if tx.youth and not youth_is_team(tx, spans):
            continue
        hit = pinned_goal(ctx, v, ch, tx, teams, players, t_pub)
        if not hit:
            continue
        mid, g = hit
        md = ctx.matches[mid]
        nat = md.get("comp") in names.national_comps
        side = {t for s in ("home", "away") for f in names.team(md[s], nat) for t in f}
        groups.setdefault((mid, goal_key(g)), {"g": g, "posts": []})["posts"].append(
            (v, ch["key"], name_runs(v["title"], words, side), name_runs(v["title"], words, side, strict=False)))
    out = {}
    for (mid, key), grp in groups.items():
        p = grp["g"]["player"]
        pid = str(p["id"])
        mine = names.player(p["id"], p.get("name"))
        own = {t for n in names.arabic(p["id"]) for t in toks(n) if len(t) >= 4 and t not in AR_GIVEN}
        lat = latin_names(p.get("name"))
        one_word = all(" " not in n for n in lat)

        def fresh(f):
            return f not in mine and not (full.get(f, set()) - {pid})

        forms, take = {}, set()
        for v, chk, runs, wins in grp["posts"]:
            for f, surf in runs:
                if fresh(f):
                    forms.setdefault(f, {"surf": surf, "posts": {}})["posts"].setdefault(v["id"], (v, chk))
            # (c): the longest words of the post whose letters are his Latin name's (one word only when his name is one word)
            hit = max(((f, surf) for f, surf in wins if fresh(f) and (len(f) > 1 or one_word)
                       and any(letters_match(surf, n) for n in lat)), key=lambda x: len(x[0]), default=None)
            if hit:
                forms.setdefault(hit[0], {"surf": hit[1], "posts": {}})["posts"].setdefault(v["id"], (v, chk))
                take.add(hit[0])
        shared = [f for f, d in forms.items() if len({c for _, c in d["posts"].values()}) >= 2]
        take |= set(shared) if len(shared) == 1 else set()
        take |= {f for f in forms if any(t == u or (loose(t) & loose(u)) for t in f for u in own)}
        for f in take:
            ps = list(forms[f]["posts"].values())
            out.setdefault(pid, {})[forms[f]["surf"]] = {
                "n": len(ps), "chs": sorted({c for _, c in ps}), "posts": sorted(v["id"] for v, _ in ps)[:10], "match": mid,
                "goal": key, "at": min(v["at"] for v, _ in ps)}
    return out


def learned_aliases(doc):
    """The learned file -> {player id: [name, ...]} for Names.add_aliases()."""
    return {str(p): [n for n in fs] for p, fs in (doc or {}).items() if isinstance(fs, dict) and fs}


def merge_learned(cur, new):
    """-> (the file with the new names added, {player id: {name: entry}} of those that were not in it)."""
    merged = {p: dict(fs) for p, fs in (cur or {}).items() if isinstance(fs, dict)}
    added = {}
    for p, fs in (new or {}).items():
        for n, e in fs.items():
            if n not in merged.get(p, {}):
                merged.setdefault(p, {})[n] = e
                added.setdefault(p, {})[n] = e
    return merged, added


# ------------------------------------------------------------------------------------------------ the step
def window(store, t, cache, workers=6):
    """The matches to follow: live, or finished and kicked off in the last 48 h (goal clips and highlights), and for their
    highlights only the finished ones of the last 7 days (a league uploads its extended highlights days later: the UAE Pro
    League's League Cup round came out 5 days after). Day files: the UAE dates of the last 4 days; older matches come from the
    cache. Match files: read again while live, when the score or status moved, and every 3 h until a day after kickoff;
    after that the cached file is final."""
    days = [(t + timedelta(hours=4) - timedelta(days=d)).strftime("%Y%m%d") for d in (0, 1, 2, 3)]
    ms = {}
    for d in days:
        try:
            x = store.get_json(f"day/{d}.json") or {}
        except Exception:
            x = {}
        for m in x.get("matches") or []:
            ms[m["id"]] = m
    far = t - timedelta(hours=FOLLOW_H)
    keep = [m for m in ms.values() if (m.get("status") in LIVE or m.get("status") in DONE)
            and ptime(m.get("kickoff_utc")) and ptime(m["kickoff_utc"]) >= far]
    seen = {m["id"] for m in keep}
    for c in cache.values():       # the day files are gone: what we read then
        d = c.get("doc") or {}
        if d.get("id") not in seen and d.get("status") in DONE and ptime(d.get("kickoff_utc")) and ptime(d["kickoff_utc"]) >= far:
            keep.append(dict(d)); seen.add(d["id"])
    need = []
    for m in keep:
        c = cache.get(str(m["id"]))
        sig = f"{m.get('status')}|{json.dumps(m.get('score'))}"
        k = ptime(m["kickoff_utc"])
        at = ptime((c or {}).get("at"))
        # a finished match is read again every 3 h for a day (FotMob adds its highlights link and corrects scorers), then kept
        fresh_ok = c and c.get("sig") == sig and m.get("status") not in LIVE and at and at > k + timedelta(hours=2) and \
            (at > t - timedelta(hours=3) or at > k + timedelta(hours=24))
        if not fresh_ok:
            need.append((m, sig))

    def one(ms_):
        m, sig = ms_
        try:
            return m, sig, store.get_json(f"match/{m['id']}.json")
        except Exception:
            return m, sig, None

    with CF.ThreadPoolExecutor(max_workers=workers) as ex:
        for m, sig, md in ex.map(one, need):
            if md:
                cache[str(m["id"])] = {"sig": sig, "at": iso(t), "doc": slim(md)}
    out = []
    for m in keep:
        c = cache.get(str(m["id"]))
        doc = dict(c["doc"]) if c else slim(m)
        # what the goal list is good for: read after the final whistle = complete; read live = complete up to that moment
        doc["_fetched"], doc["_fstatus"] = (c["at"], c["doc"].get("status")) if c else (iso(t), "summary")
        doc["status"], doc["score"] = m.get("status"), m.get("score") or doc.get("score")
        out.append(doc)
    for k_ in list(cache):
        c = cache[k_]
        if not ptime(c.get("doc", {}).get("kickoff_utc")) or ptime(c["doc"]["kickoff_utc"]) < far - timedelta(hours=24):
            del cache[k_]
    return out


def slim(md):
    keep = ("id", "comp", "kickoff_utc", "status", "score", "periods", "highlights")
    d = {k: md.get(k) for k in keep}
    for side in ("home", "away"):
        t = md.get(side) or {}
        d[side] = {"id": t.get("id"), "name": t.get("name"), "name_ar": t.get("name_ar")}
    d["events"] = [{k: e.get(k) for k in ("type", "minute", "added", "team", "player", "score", "clip")}
                   for e in md.get("events") or [] if e.get("type") in ("goal", "penalty_goal", "own_goal")]
    d["_clips"] = clip_uses(md.get("events"))        # over every event, cards too: FotMob's summary on all of them (fotmob_links)
    return d


def oembed(vid):
    """YouTube's oEmbed: 200 = public and embeddable, 401 = embedding off (link only), 404/400 = gone or private."""
    try:
        r = urllib.request.urlopen(urllib.request.Request("https://www.youtube.com/oembed?format=json&url=" +
                                                          urllib.parse.quote("https://www.youtube.com/watch?v=" + vid), headers={"User-Agent": RD.UA}), timeout=15)
        d = json.loads(r.read())
        return {"s": 200, "title": d.get("title"), "author": d.get("author_name")}
    except urllib.error.HTTPError as e:
        return {"s": e.code}
    except Exception:
        return {"s": 0}


def card(v, conf, chmap, found="tifo", kind=None):
    ch = chmap.get(v.get("ch")) or {}
    c = {"id": v["id"], "url": v["url"], "title": v.get("title"), "source": v.get("source", "youtube"),
         "channel": ch.get("name") or v.get("channel") or "", "published": v.get("at"), "image": v.get("image"),
         "embed": v.get("embed", v.get("source") == "youtube"), "vertical": bool(v.get("vertical")), "lang": ch.get("lang"),
         "conf": conf, "found_by": found}
    if kind:
        c["kind"] = kind            # highlights: "summary" (ملخص) or "goals" (the goals only, «أهداف المباراة»)
    return c


def pack(lst, oe, chmap, hl=False):
    """(video, conf) pairs -> the published cards, one per video: a gone or private YouTube video is dropped (oEmbed
    400/403/404), one with embedding off is kept as a link."""
    seen, res = set(), []
    for v, conf in lst:
        o = oe.get(v["id"], {})
        if v["id"] in seen or o.get("s") in (400, 403, 404):
            continue
        seen.add(v["id"])
        title = v.get("title") or o.get("title")
        t = Text(title or "ملخص")
        # a title with the result alone is a broadcaster's summary (Abu Dhabi Sports' 3 minutes: chances, saves, the goals)
        kind = ("summary" if t.summary or (t.result_head and not t.hl) else "goals") if hl else None
        res.append(card(dict(v, embed=(o.get("s") != 401) if v.get("source") == "youtube" else False, title=title, channel=o.get("author")),
                        conf, chmap, "fotmob" if v.get("fotmob") else "tifo", kind))
    return res


def sort_highlights(cards, end):
    """The full summary first (out after the final whistle), one that plays on the page before one that opens YouTube (beIN
    turns embedding off), Arabic channels before others, then the most confident, then the first out."""
    return sorted(cards, key=lambda c: (0 if (end and ptime(c.get("published")) and ptime(c["published"]) >= end - timedelta(minutes=5)) or c.get("found_by") == "fotmob" else 1,
                                        0 if c.get("embed") else 1, 0 if c.get("kind") == "summary" else 1, 0 if c.get("lang") == "ar" else 1,
                                        -(c.get("conf") or 0), c.get("published") or ""))


def sort_goal(cards):
    return sorted(cards, key=lambda c: (0 if c.get("embed") else 1, 0 if c.get("lang") == "ar" else 1, -(c.get("conf") or 0), c.get("published") or ""))


def merge_cards(a, b, drop=()):
    """The cards of a, then those of b, one per video id; the ids in `drop` (blocked, gone) left out."""
    seen, out = set(), []
    for c in list(a or []) + list(b or []):
        if not c.get("id") or c["id"] in seen or c["id"] in drop:
            continue
        seen.add(c["id"])
        out.append(c)
    return out


def clip_uses(events):
    """{YouTube id: how many of the match's events carry it as their clip}."""
    out = {}
    for e in events or []:
        vid = yt_id(e.get("clip")) if e.get("clip") else None
        if vid:
            out[vid] = out.get(vid, 0) + 1
    return out


def fotmob_links(found, matches, vids, blocked):
    """FotMob's own links in the match files, the match's highlights and a clip per goal event, into `found`. For many
    leagues FotMob copies the match's summary onto every event, goals, cards and VAR alike (2026-11-19: Al Jazira - Al Wasl,
    Kuwait SC - Nasaf): a link on more than one event, or the match's own highlights link, is the summary, so it goes with
    the highlights and never under a goal, whose row would open the whole match."""
    for md in matches:
        hl = md.get("highlights")
        hls = hl if isinstance(hl, list) else [hl] if hl else []
        hl_ids = {yt_id(h.get("url")) for h in hls}
        uses = md.get("_clips") or clip_uses(md.get("events"))

        def add_hl(vid, image=None):
            v = vids.get(vid) or {"id": vid, "source": "youtube", "url": "https://www.youtube.com/watch?v=" + vid, "title": None,
                                   "at": None, "ch": None, "image": image or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"}
            found.setdefault(md["id"], {"highlights": [], "goals": {}})["highlights"].append((dict(v, fotmob=True), 100))

        for h in hls:
            vid = yt_id(h.get("url"))
            if vid and vid not in blocked:
                add_hl(vid, h.get("image"))
        shared = set()
        for e in md.get("events") or []:
            vid = yt_id(e.get("clip")) if e.get("clip") else None
            if not vid or not (e.get("player") and e["player"].get("id")) or vid in blocked:
                continue
            if uses.get(vid, 0) > 1 or vid in hl_ids:
                if vid not in hl_ids and vid not in shared:
                    add_hl(vid)
                shared.add(vid)
                continue
            v = vids.get(vid) or {"id": vid, "source": "youtube", "url": "https://www.youtube.com/watch?v=" + vid, "title": None,
                                   "at": None, "ch": None, "image": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"}
            found.setdefault(md["id"], {"highlights": [], "goals": {}})["goals"].setdefault(goal_key(e), []).append((dict(v, fotmob=True), 100))
    return found


def own_clip_keys(doc):
    """The goal keys of a media file that have a clip of their own: a video filed under that goal alone and not the match's
    highlights (a summary filed under every goal is not that goal's clip)."""
    gm = (doc or {}).get("goals") or {}
    uses = {}
    for k, l in gm.items():
        for c in l:
            uses.setdefault(c.get("url"), set()).add(k)
    hl = {c.get("url") for c in (doc or {}).get("highlights") or []}
    return {k for k, l in gm.items() if any(len(uses[c.get("url")]) == 1 and c.get("url") not in hl for c in l)}


def load_names(store, cfg_national, cache_dir=None):
    import yaml
    rd = lambda p: json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
    teams = (store.get_json("teams.json") or {}).get("teams") or {}
    fm = {}
    cache_dir = cache_dir or os.path.join(HERE, ".cache")
    fp = os.path.join(cache_dir, "fm_names_ar.json")
    try:
        # an empty map is never kept for the day: the one of 2026-12-18 rode the runs' state and no goal clip named its scorer
        if not os.path.exists(fp) or time.time() - os.path.getmtime(fp) > 86400 or os.path.getsize(fp) < 1000:
            got = store.get_json("history/fm/names_ar.json")
            if got and got.get("players"):
                os.makedirs(cache_dir, exist_ok=True)
                with open(fp, "w", encoding="utf-8", newline="\n") as f:
                    json.dump({"teams": got.get("teams") or {}, "players": got.get("players") or {}}, f, ensure_ascii=False)
        fm = rd(fp)
    except Exception:
        fm = rd(fp)
    al = yaml.safe_load(open(os.path.join(HERE, "aliases.yaml"), encoding="utf-8")) or {}
    try:                                             # not published yet, or unreadable: the other names are enough to run
        pa = store.get_state(PLAYER_ALIASES) or {}
    except Exception:
        pa = {}
    names = Names(teams, rd(os.path.join(ROOT, "names", "players_ar.json")), rd(os.path.join(ROOT, "names", "clubs_ar.json")), fm, al,
                  rd(os.path.join(HERE, "nations.json")), cfg_national, player_aliases=dict(pa.get("players", pa)))
    try:
        names.add_aliases(learned_aliases(store.get_state(LEARNED)))
    except Exception:
        pass
    return names


def national_comps():
    import config
    return frozenset(c["id"] for c in config.competitions() if c.get("scope") == "national" or c["id"] in NATIONAL_EXTRA)


def needed(chs, matches):
    """The channels worth reading this run: a club's or federation's when its team played, a league's when its competition
    did, a broadcaster's or confederation's always."""
    teams = {t for m in matches for t in (m["home"]["id"], m["away"]["id"])}
    comps = {m.get("comp") for m in matches}
    out = []
    for ch in chs:
        if ch.get("team"):
            if ch["team"] in teams:
                out.append(ch)
        elif ch.get("comps"):
            if ch["comps"] & comps:
                out.append(ch)
        else:
            out.append(ch)
    return out


VIDEO_FRESH_H = 6            # «فيديو الهدف نزل»: a clip of a goal older than this is not news any more


def _hand_over(jobs):
    import push as PUSH
    PUSH.invoke(jobs)


def video_push(st, matches, clip_goals, t, hand_over, log=print, followed=None):
    """«فيديو الهدف نزل» (item 7, 2026-10-06): the goals whose FIRST official clip came out since the last run go to the push
    sender, one job per goal (push.video_jobs: keyed by the score the goal made, «video:2-1»), handed over in one invoke.
    Here, in the journal step that attaches the clips (every 15 min), never in the poller's minute loop.

    Once per goal, three ways: state/news/media.json `video_push.done` lists the goal keys handed over (written with the run's
    state), the sender claims «video:<score>» in DynamoDB before it sends (a re-run after a run that died, or a goal key the
    feed rewrote, 87' -> 88', loses that claim), and a goal older than VIDEO_FRESH_H is marked done, never sent. The very
    first run (no `since` yet) only records what is attached already: those clips came out before this feature."""
    vp = st.setdefault("video_push", {})
    first = "since" not in vp
    done = vp.setdefault("done", {})
    by_id = {m["id"]: m for m in matches}
    jobs, marks = [], []
    for mid, keys in clip_goals.items():
        md = by_id.get(mid)
        have = done.setdefault(str(mid), [])
        new = [k for k in keys if k not in have]
        if not md or not new:
            continue
        if first:
            have += new
            continue
        evs = {goal_key(e): e for e in goals_of(md)}
        fresh = {}
        for k in new:
            e = evs.get(k)
            if not e:
                continue                                   # the goal's key moved in the match file: the next run has it
            gt = e.get("lb")
            if not gt or t - gt > timedelta(hours=VIDEO_FRESH_H):
                have.append(k)                             # history: never sent
                continue
            fresh[k] = e
        if fresh:
            import push as PUSH
            js = PUSH.video_jobs(md, fresh, now=t.timestamp(), followed=followed)   # «تابع اللاعب»: the scorer's followers
            jobs += js
            marks += [(str(mid), k) for k in fresh]
    if first:
        vp["since"] = iso(t)
    if jobs:
        try:
            hand_over(jobs)
        except Exception as e:                             # not marked: the next run hands them over again (the sender dedupes)
            log(json.dumps({"video_push_error": f"{type(e).__name__}: {str(e)[:160]}"}, ensure_ascii=False))
            return {"jobs": 0, "error": True}
        for mid, k in marks:
            done[mid].append(k)
    live = {str(m["id"]) for m in matches}
    for k in [k for k in done if k not in live]:
        del done[k]
    return {"jobs": len(jobs), "baseline": first}


def step(store, cfg, t=None, prefetched=None, xbox=None, dry=False, explain=None, log=print, push="auto"):
    """One run: read what is needed, match, write the media files that changed. Returns a summary dict.
    push: "auto" = hand new goal clips to the web push sender when this is production (S3) and not a dry run; None = never;
    a callable(jobs) = that (tests)."""
    t0 = time.time()
    t = t or now()
    st = store.get_state(STATE) or {}
    cache = st.setdefault("matches", {})
    matches = window(store, t, cache)
    if not matches:                   # nothing live or finished in the last 48 h: nothing to read
        st["run"] = {"at": iso(t), "matches": 0, "secs": round(time.time() - t0, 1)}
        if not dry:
            store.put_state(STATE, st)
        return dict(st["run"], found={})
    chs = channels(cfg)
    xacc = (cfg.get("x") or {}).get("accounts") or []
    chmap = {c["key"]: c for c in chs + x_channels(xacc)}
    want = needed(chs, matches) if matches else []
    feeds, errs = fetch_feeds(want, prefetched) if want else ({}, {})
    vids = st.setdefault("videos", {})
    for key, items in feeds.items():
        ch = chmap.get(key)
        for it in items or []:
            v = video_from_item(it, ch)
            if v and v["id"] not in vids:
                vids[v["id"]] = v
    for v in x_videos(xbox, xacc):
        vids.setdefault(v["id"], v)["made"] = v.get("made")      # also onto a post stored before `made` was read
    cut = iso(t - timedelta(hours=KEEP_VIDEOS_H))
    for k in [k for k, v in vids.items() if (v.get("at") or "") < cut]:
        del vids[k]
    names = load_names(store, national_comps())
    blocked = set(str(x) for x in ((cfg.get("media") or {}).get("block") or []))
    trace = []                                           # also the morning report's (news/media_missed.py)
    found = attach(list(vids.values()), matches, names, chmap, trace, blocked)
    # the names this run's posts taught (learn()): kept, and the clips they place filed in this same run
    try:
        cur_l = store.get_state(LEARNED) or {}
        merged_l, added_l = merge_learned(cur_l, learn(list(vids.values()), matches, names, chmap, blocked))
        if added_l:
            names.add_aliases(learned_aliases(added_l))
            trace = []
            found = attach(list(vids.values()), matches, names, chmap, trace, blocked)
            log(json.dumps({"learned": {p: list(fs) for p, fs in added_l.items()}}, ensure_ascii=False))
            if not dry:
                store.put_state(LEARNED, merged_l)
    except Exception as e:                               # never the step's failure
        errs["learn"] = f"{type(e).__name__}: {str(e)[:160]}"
    fotmob_links(found, matches, vids, blocked)          # FotMob's own links: the match's highlights and a clip per goal event
    # embed checks, once per attached YouTube video (a gone video is dropped, a no-embed one opens on YouTube)
    oe = st.setdefault("oembed", {})
    todo = {v["id"] for r in found.values() for v, _ in r["highlights"] + [x for l in r["goals"].values() for x in l]
            if v.get("source") == "youtube" and (v["id"] not in oe or (oe[v["id"]].get("s") in (0, None) and
                                                                       (ptime(oe[v["id"]].get("at")) or t) < t - timedelta(hours=1)))}
    if todo and not dry:
        with CF.ThreadPoolExecutor(max_workers=4) as ex:
            for vid, r in zip(todo, ex.map(oembed, todo)):
                oe[vid] = dict(r, at=iso(t))
    for k in [k for k, v in oe.items() if (v.get("at") or "") < iso(t - timedelta(days=7))]:
        del oe[k]
    gen = iso(t)
    outs = st.setdefault("out", {})
    # the cards news/media_backfill.py found for these matches (videos older than this run's feeds and inbox hold): kept in
    # every file written here, never taken away by a run that no longer sees them
    extra = (store.get_state(EXTRA) or {}).get("matches") or {}
    gone = {k for k, o in oe.items() if o.get("s") in (400, 403, 404)} | blocked
    written, recent, clip_goals, docs = 0, [], {}, {}
    for md in matches:
        r = found.get(md["id"])
        ex = extra.get(str(md["id"])) or {}
        if not r and not ex:
            continue
        r = r or {"highlights": [], "goals": {}}
        end = match_end(md)
        hl = sort_highlights(merge_cards(pack(r["highlights"], oe, chmap, hl=True),
                                         [c for c in ex.get("highlights") or [] if not vetoed(c, goal=False)], gone), end)
        goals = {k: pack(l, oe, chmap) for k, l in r["goals"].items()}
        for k, l in (ex.get("goals") or {}).items():
            goals[k] = merge_cards(goals.get(k), [c for c in l if not vetoed(c)], gone)
        goals = {k: sort_goal(l) for k, l in goals.items() if l}
        if goals:
            clip_goals[md["id"]] = list(goals)
        if not hl and not goals and str(md["id"]) not in outs:
            continue
        doc = {"generated": gen, "match": md["id"], "highlights": hl, "goals": goals}
        docs[md["id"]] = doc
        h = hashlib.md5(json.dumps({k: v for k, v in doc.items() if k != "generated"}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if outs.get(str(md["id"])) != h:
            if not dry:
                store.put_json(f"media/{md['id']}.json", doc, cache="hot")
            outs[str(md["id"])] = h
            written += 1
        recent.append({"id": md["id"], "comp": md.get("comp"), "kickoff_utc": md.get("kickoff_utc"), "status": md.get("status"),
                       "score": md.get("score"), "home": md.get("home"), "away": md.get("away"), "highlights": len(hl),
                       "goals": sum(len(l) for l in goals.values())})
    for k in [k for k in outs if k not in {str(m["id"]) for m in matches} and k not in cache]:
        del outs[k]
    recent.sort(key=lambda r: r.get("kickoff_utc") or "", reverse=True)
    rdoc = {"generated": gen, "matches": recent}
    rh = hashlib.md5(json.dumps(recent, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if st.get("recent_hash") != rh and not dry:
        store.put_json("media/recent.json", rdoc, cache="hot")
        st["recent_hash"] = rh
    hand = None if dry or push is None else push if callable(push) else \
        _hand_over if type(getattr(store, "b", None)).__name__ == "S3Backend" and os.environ.get("TIFO_VIDEO_PUSH", "1") != "0" else None
    vres = video_push(st, matches, clip_goals, t, hand, log, followed=store.get_state("push_players.json", {}) or {}) if hand else None
    # the goals that ended without a clip, the posts that looked like them and why each was turned down: the 08:00 email
    try:
        from news import media_missed as MM
        new = MM.build(matches, docs, list(vids.values()), names, chmap, trace, t)
        if new and not dry:
            cur = store.get_state(MM.MISSED) or {}
            days = MM.merge(cur.get("days"), new, t)
            if days != cur.get("days"):
                store.put_state(MM.MISSED, {"generated": gen, "days": days})
    except Exception as e:                               # never the step's failure
        errs["missed"] = f"{type(e).__name__}: {str(e)[:160]}"
    st["run"] = {"at": gen, "matches": len(matches), "channels": len(want), "videos": len(vids), "with_media": len(recent),
                 "written": written, "errors": errs, "secs": round(time.time() - t0, 1), **({"video_push": vres} if vres else {})}
    if not dry:
        store.put_state(STATE, st)
    if explain is not None:
        for tr in trace:
            if explain in (True, "all") or str(tr.get("match")) == str(explain):
                log(json.dumps(tr, ensure_ascii=False))
    return dict(st["run"], found={m: {"highlights": len(r["highlights"]), "goals": len(r["goals"])} for m, r in found.items()})


def main(argv=None):
    import yaml
    from store import Store, S3Backend, LocalBackend
    ap = argparse.ArgumentParser()
    ap.add_argument("--local"); ap.add_argument("--dry", action="store_true"); ap.add_argument("--explain", nargs="?", const="all")
    ap.add_argument("--no-push", action="store_true", help="never hand goal clips to the web push sender («فيديو الهدف نزل»)")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    bucket = os.environ.get("BUCKET", "elyoxe-football-574771023173-ap-south-1")
    store = Store(LocalBackend(a.local)) if a.local else Store(S3Backend(bucket))
    cfg = yaml.safe_load(open(os.path.join(HERE, "sources.yaml"), encoding="utf-8"))
    xbox = store.get_state("news/x-inbox.json") or {}
    res = step(store, cfg, xbox=xbox, dry=a.dry, explain=a.explain, push=None if a.no_push else "auto")
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
