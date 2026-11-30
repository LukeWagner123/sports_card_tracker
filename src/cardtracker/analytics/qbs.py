"""QB card prices against wins, playoffs, fantasy output and defense, season by season.

The card for every QB is his Panini Prizm base rookie, graded PSA 10 and PSA 9: the standard
issue, so QBs compare like for like. QBs whose rookie year predates Prizm (2012) have none and are
left out. A QB-season counts when he started 6+ regular-season games.

- Price change for a season: median price Feb 15-Mar 31 after it over median Aug 1-Sep 10 before
  it, in logs, minus the same change for the football market (median across all tracked football
  cards in that grade). "Regular season" stops at Dec 26-Jan 14, before most playoff games.
- Expected wins: each start's win probability from the closing spread (normal, sd 13.5 points).
  Surprise wins = actual - expected. Preseason expectation: the spreads of weeks 1-3 only, which
  are set before the season says much.
- Defense: team points allowed per regular-season game, ranked 1 (fewest) to 32.

Hindsight: everything but the August test uses results known only after the season.
"""

import math
import sqlite3
import statistics as st
from collections import defaultdict
from datetime import date

from cardtracker.ingest.cardhedge import _fold_name

MIN_STARTS = 10           # over the study's seasons, to count as a starting QB
SEASON_STARTS = 6         # in a season, for that season to count
SD_POINTS = 13.5


def win_prob(points_favoured: float) -> float:
    return 0.5 * (1 + math.erf(points_favoured / SD_POINTS / math.sqrt(2)))


def _windows(s: int) -> dict[str, tuple[str, str]]:
    return {"start": (f"{s}-08-01", f"{s}-09-10"), "mid": (f"{s}-12-26", f"{s + 1}-01-14"),
            "end": (f"{s + 1}-02-15", f"{s + 1}-03-31")}


def _ols(rows: list[list[float]], y: list[float]) -> tuple[list[float], float]:
    """Least squares on standardised columns (intercept first); returns coefficients and R^2."""
    cols = list(zip(*rows))
    mu = [st.mean(c) for c in cols]
    sd = [st.pstdev(c) or 1.0 for c in cols]
    X = [[1.0] + [(v - m) / s for v, m, s in zip(r, mu, sd)] for r in rows]
    k = len(X[0])
    A = [[sum(x[i] * x[j] for x in X) for j in range(k)] + [sum(x[i] * t for x, t in zip(X, y))] for i in range(k)]
    for i in range(k):
        p = max(range(i, k), key=lambda r: abs(A[r][i]))
        A[i], A[p] = A[p], A[i]
        if abs(A[i][i]) < 1e-12:
            return [0.0] * k, 0.0
        for r in range(k):
            if r != i:
                f = A[r][i] / A[i][i]
                A[r] = [a - f * b for a, b in zip(A[r], A[i])]
    b = [A[i][k] / A[i][i] for i in range(k)]
    fit = [sum(bi * xi for bi, xi in zip(b, x)) for x in X]
    my = st.mean(y)
    tot = sum((t - my) ** 2 for t in y)
    return b, (1 - sum((t - f) ** 2 for t, f in zip(y, fit)) / tot) if tot else 0.0


def _pct(log_change: float | None) -> float | None:
    return round(math.expm1(log_change) * 100, 1) if log_change is not None else None


def build(conn: sqlite3.Connection, seasons: range = range(2021, 2026), nflverse: dict | None = None) -> dict:
    games = conn.execute(
        "SELECT game_id, season, week, game_type, home, away, home_score, away_score, home_qb, away_qb, spread_line "
        "FROM games WHERE league = 'NFL' AND home_qb IS NOT NULL").fetchall()

    # --- starts, wins, expectation, playoffs; team points allowed --------------------------------
    qs: dict = defaultdict(lambda: {"starts": 0, "wins": 0.0, "exp": 0.0, "teams": defaultdict(int),
                                    "post_wins": 0.0, "super_bowl": False})
    allowed: dict = defaultdict(lambda: [0, 0])
    post_games: dict = defaultdict(int)
    pre_exp: dict = defaultdict(list)
    names: dict[str, str] = {}
    first_start: dict[str, int] = {}
    for g in games:
        s = g["season"]
        for side, own, opp, sign in (("home", g["home_score"], g["away_score"], 1), ("away", g["away_score"], g["home_score"], -1)):
            team = g[side]
            if g["game_type"] == "REG":
                allowed[(s, team)][0] += opp
                allowed[(s, team)][1] += 1
                if g["spread_line"] is not None and g["week"] is not None and g["week"] <= 3:
                    pre_exp[(s, team)].append(win_prob(sign * g["spread_line"]))
            else:
                post_games[(s, team)] += 1
            qb = g[f"{side}_qb"]
            if qb:
                first_start[_fold_name(qb)] = min(first_start.get(_fold_name(qb), s), s)
            if not qb or s not in seasons:
                continue
            key = _fold_name(qb)
            names.setdefault(key, qb)
            q = qs[(key, s)]
            won = 1.0 if own > opp else 0.5 if own == opp else 0.0
            if g["game_type"] == "REG":
                q["starts"] += 1
                q["wins"] += won
                q["teams"][team] += 1
                q["exp"] += win_prob(sign * (g["spread_line"] or 0.0))
            else:
                q["post_wins"] += won
                q["super_bowl"] |= g["game_type"] == "SB"
    def_rank = {}
    for s in seasons:
        ranked = sorted((pa / n, t) for (ss, t), (pa, n) in allowed.items() if ss == s and n)
        def_rank.update({(s, t): i for i, (_, t) in enumerate(ranked, 1)})

    total_starts: dict = defaultdict(int)
    for (key, _), q in qs.items():
        total_starts[key] += q["starts"]
    starters = {k for k, n in total_starts.items() if n >= MIN_STARTS}

    # --- players, fantasy points, the Prizm rookie --------------------------------------------
    players = {}
    # Two rows can share a name ('Gardner Minshew' from stats, 'Gardner Minshew II' from cards): take the carded one.
    for r in conn.execute("SELECT p.id, p.name, p.debut_season FROM players p WHERE p.sport = 'football' ORDER BY "
                          "(SELECT COUNT(*) FROM cards c WHERE c.player_id = p.id AND c.set_name = 'Prizm') DESC, p.id"):
        players.setdefault(_fold_name(r["name"]), r)
    ppg: dict = defaultdict(list)
    for r in conn.execute("SELECT g.player_id, g.game_id, g.fantasy_ppr FROM player_games g WHERE g.fantasy_ppr IS NOT NULL"):
        s, wk = int(r["game_id"][:4]), int(r["game_id"][5:7])
        if wk <= 18:
            ppg[(r["player_id"], s)].append(r["fantasy_ppr"])

    def prizm_rookie(p) -> tuple[int, int] | None:
        r = conn.execute(
            "SELECT id, year FROM cards WHERE player_id = ? AND set_name = 'Prizm' AND parallel = 'Base' "
            "AND (year = ? OR (? IS NULL AND is_rookie = 1)) ORDER BY year LIMIT 1",
            (p["id"], p["debut_season"], p["debut_season"])).fetchone()
        return (r["id"], r["year"]) if r else None

    # --- prices --------------------------------------------------------------------------------
    def window(cid: int, grade: int, lo: str, hi: str) -> float | None:
        v = [r[0] for r in conn.execute("SELECT price_usd FROM price_snapshots WHERE card_id = ? AND grader = 'PSA' AND grade = ? "
                                        "AND snapshot_date BETWEEN ? AND ?", (cid, grade, lo, hi))]
        return st.median(v) if len(v) >= 3 else None

    football = [r[0] for r in conn.execute(
        "SELECT c.id FROM cards c JOIN players p ON p.id = c.player_id WHERE p.sport = 'football' AND c.parallel = 'Base'")]
    market: dict = {}
    for s in seasons:
        w = _windows(s)
        for grade in (10, 9):
            full, reg = [], []
            for cid in football:
                a, z, e = window(cid, grade, *w["start"]), window(cid, grade, *w["mid"]), window(cid, grade, *w["end"])
                if a and e:
                    full.append(math.log(e / a))
                if a and z:
                    reg.append(math.log(z / a))
            market[(s, grade)] = (st.median(full) if len(full) >= 15 else None, st.median(reg) if len(reg) >= 15 else None)

    # --- QB-season rows -------------------------------------------------------------------------
    rows, coverage = [], {"starters": len(starters), "with_prizm": [], "no_prizm_card": [], "not_tracked": []}
    cards_of = {}
    for key in sorted(starters):
        p = players.get(key)
        card = prizm_rookie(p) if p else None
        if card:
            cards_of[key] = (p, card)
            coverage["with_prizm"].append(names[key])
        else:
            # Prizm began in 2012: a QB starting before then has no Prizm rookie card.
            debut = (p["debut_season"] if p else None) or first_start.get(key)
            (coverage["no_prizm_card"] if debut is not None and debut < 2012 else coverage["not_tracked"]).append(names[key])
    for (key, s), q in sorted(qs.items()):
        if key not in starters or q["starts"] < SEASON_STARTS:
            continue
        team = max(q["teams"], key=q["teams"].get)
        p, card = cards_of.get(key, (players.get(key), None))
        pid = p["id"] if p else None
        cur, prev = ppg.get((pid, s), []), ppg.get((pid, s - 1), [])
        pe = pre_exp.get((s, team))
        row = {"qb": names[key], "season": s, "team": team, "starts": q["starts"], "wins": q["wins"],
               "win_pct": round(q["wins"] / q["starts"], 3), "exp_win_pct": round(q["exp"] / q["starts"], 3),
               "pre_exp_win_pct": round(sum(pe) / len(pe), 3) if pe else None,
               "made_playoffs": post_games[(s, team)] > 0, "playoff_wins": q["post_wins"], "super_bowl": q["super_bowl"],
               "def_rank": def_rank.get((s, team)), "ppg": round(st.mean(cur), 1) if len(cur) >= 4 else None,
               "ppg_prev": round(st.mean(prev), 1) if len(prev) >= 4 else None,
               "card_id": card[0] if card else None, "card_year": card[1] if card else None}
        if card:
            w = _windows(s)
            for grade in (10, 9):
                a, z, e = (window(card[0], grade, *w[k]) for k in ("start", "mid", "end"))
                full_m, reg_m = market[(s, grade)]
                row[f"price{grade}_start"], row[f"price{grade}_end"] = a, e
                ex = math.log(e / a) - full_m if a and e and full_m is not None else None
                reg = math.log(z / a) - reg_m if a and z and reg_m is not None else None
                row[f"ex{grade}"] = ex
                row[f"reg{grade}"] = reg
                row[f"post{grade}"] = ex - reg if ex is not None and reg is not None else None
        # The Silver Prizm of the same rookie card: a second, pricier standard, and the only Prizm
        # rookie Card Hedge lists for some QBs. Against the same base-card market.
        silver = conn.execute("SELECT id FROM cards WHERE player_id = ? AND set_name = 'Prizm' AND parallel = 'Silver Prizm' "
                              "ORDER BY year LIMIT 1", (pid,)).fetchone() if pid else None
        if silver:
            w = _windows(s)
            for grade in (10, 9):
                a, e = window(silver["id"], grade, *w["start"]), window(silver["id"], grade, *w["end"])
                full_m = market[(s, grade)][0]
                row[f"exs{grade}"] = math.log(e / a) - full_m if a and e and full_m is not None else None
        rows.append(row)

    by = {(r["qb"], r["season"]): r for r in rows}
    for r in rows:
        p = by.get((r["qb"], r["season"] - 1))
        r["prev_win_pct"] = p["win_pct"] if p else None
        r["prev_playoff_wins"] = p["playoff_wins"] if p else None

    if nflverse:
        enrich(rows, nflverse)
    hist: dict = defaultdict(lambda: defaultdict(list))
    for r in conn.execute("SELECT s.card_id, s.grade, s.snapshot_date, s.price_usd FROM price_snapshots s JOIN cards c ON c.id = s.card_id "
                          "JOIN players p ON p.id = c.player_id WHERE p.sport = 'football' AND c.parallel = 'Base' AND s.grader = 'PSA' "
                          "AND s.grade IN (9, 10) AND s.price_usd > 0 ORDER BY s.snapshot_date"):
        hist[str(r["card_id"])][f"PSA {int(r['grade'])}"].append((r["snapshot_date"], r["price_usd"]))

    return {"as_of": date.today().isoformat(), "seasons": [seasons.start, seasons.stop - 1], "coverage": coverage,
            "deep": {f"psa{g}": deep(rows, hist, g) for g in (10, 9)},
            "market": {f"{s}": {f"psa{g}": _pct(market[(s, g)][0]) for g in (10, 9)} for s in seasons},
            "findings": {f"psa{g}": findings(rows, g) for g in (10, 9)},
            "silver": {f"psa{g}": silver_compare(rows, g) for g in (10, 9)},
            "rows": [{k: (_pct(v) if k[:2] in ("ex", "re", "po") and k not in ("exp_win_pct",) and isinstance(v, float) else v)
                      for k, v in r.items()} for r in rows]}


def findings(rows: list[dict], g: int) -> dict:
    R = [r for r in rows if r.get(f"ex{g}") is not None]
    if len(R) < 15:
        return {"n": len(R)}

    def group(label: str, sel: list[dict], key: str = f"ex{g}") -> dict:
        v = [r[key] for r in sel if r.get(key) is not None]
        return {"label": label, "n": len(v), "median": _pct(st.median(v)) if v else None,
                "beat": round(sum(x > 0 for x in v) / len(v), 2) if v else None}

    def delta(r):
        return r["ppg"] - r["ppg_prev"] if r["ppg"] is not None and r["ppg_prev"] is not None else None

    outcomes = [group("Missed playoffs", [r for r in R if not r["made_playoffs"]]),
                group("Made playoffs, lost first game", [r for r in R if r["made_playoffs"] and r["playoff_wins"] == 0]),
                group("Won 1+ playoff game", [r for r in R if r["playoff_wins"] >= 1]),
                group("Started the Super Bowl", [r for r in R if r["super_bowl"]]),
                group("Pts/game down 3+ vs last season", [r for r in R if (d := delta(r)) is not None and d <= -3]),
                group("Pts/game up 3+ vs last season", [r for r in R if (d := delta(r)) is not None and d >= 3]),
                group("Top-10 defense", [r for r in R if r["def_rank"] and r["def_rank"] <= 10]),
                group("Bottom-10 defense", [r for r in R if r["def_rank"] and r["def_rank"] >= 23])]
    timing = []
    for label, f in (("Missed playoffs", lambda r: not r["made_playoffs"]),
                     ("Made playoffs, lost first game", lambda r: r["made_playoffs"] and r["playoff_wins"] == 0),
                     ("Won 1+ playoff game", lambda r: r["playoff_wins"] >= 1), ("Started the Super Bowl", lambda r: r["super_bowl"])):
        sel = [r for r in R if f(r) and r.get(f"reg{g}") is not None]
        timing.append({"label": label, "n": len(sel), "regular": group("", sel, f"reg{g}")["median"],
                       "playoffs": group("", sel, f"post{g}")["median"]})

    def model(label: str, cols: list[tuple[str, callable]], sel: list[dict]) -> dict:
        data = [([f(r) for _, f in cols], r[f"ex{g}"]) for r in sel]
        data = [(x, y) for x, y in data if None not in x]
        if len(data) < 15:
            return {"label": label, "n": len(data)}
        b, r2 = _ols([x for x, _ in data], [y for _, y in data])
        return {"label": label, "n": len(data), "r2": round(r2, 2),
                "terms": [{"name": n, "per_sd": round(bi * 100, 1)} for (n, _), bi in zip(cols, b[1:])]}

    surprise = model("What moved cards during the season (per 1 standard deviation, % points)", [
        ("Expected win % (Vegas)", lambda r: r["exp_win_pct"]),
        ("Surprise win % (actual - expected)", lambda r: r["win_pct"] - r["exp_win_pct"]),
        ("Playoff wins", lambda r: r["playoff_wins"]),
        ("Change in fantasy pts/game", delta),
        ("Defense rank (higher = worse defense)", lambda r: r["def_rank"])], R)
    august = model("Known in August", [
        ("Preseason expected win % (weeks 1-3 spreads)", lambda r: r["pre_exp_win_pct"]),
        ("Last season's win %", lambda r: r["prev_win_pct"]),
        ("Last season's playoff wins", lambda r: r["prev_playoff_wins"]),
        ("Years since rookie card", lambda r: r["season"] - r["card_year"])], R)
    gap = lambda r: r["pre_exp_win_pct"] - r["prev_win_pct"] if r["pre_exp_win_pct"] is not None and r["prev_win_pct"] is not None else None
    august_rule = [group("Vegas expects better than last season", [r for r in R if (x := gap(r)) is not None and x >= 0.05]),
                   group("About the same", [r for r in R if (x := gap(r)) is not None and abs(x) < 0.05]),
                   group("Vegas expects worse", [r for r in R if (x := gap(r)) is not None and x <= -0.05])]
    by_season = []
    for s in sorted({r["season"] for r in R}):
        sel = [r for r in R if r["season"] == s]
        if len(sel) >= 5:
            a, y = [r["win_pct"] for r in sel], [r[f"ex{g}"] for r in sel]
            ma, my = st.mean(a), st.mean(y)
            den = math.sqrt(sum((p - ma) ** 2 for p in a) * sum((q - my) ** 2 for q in y))
            by_season.append({"season": s, "n": len(sel), "median": _pct(st.median(y)),
                              "corr_win": round(sum((p - ma) * (q - my) for p, q in zip(a, y)) / den, 2) if den else None})
    return {"n": len(R), "qbs": len({r["qb"] for r in R}), "overall": group("All QB-seasons", R),
            "outcomes": outcomes, "timing": timing, "surprise": surprise, "august": august,
            "august_rule": august_rule, "by_season": by_season}


def silver_compare(rows: list[dict], g: int) -> dict:
    """Silver Prizm vs the base card in the same QB-seasons, and outcome groups on Silver alone."""
    both = [r for r in rows if r.get(f"ex{g}") is not None and r.get(f"exs{g}") is not None]
    only = [r for r in rows if r.get(f"exs{g}") is not None]
    out = {"n": len(only), "qbs": len({r["qb"] for r in only}), "paired": len(both)}
    if both:
        out["base_median"] = _pct(st.median([r[f"ex{g}"] for r in both]))
        out["silver_median"] = _pct(st.median([r[f"exs{g}"] for r in both]))
    groups = []
    for label, f in (("Missed playoffs", lambda r: not r["made_playoffs"]), ("Made playoffs", lambda r: r["made_playoffs"])):
        v = [r[f"exs{g}"] for r in only if f(r)]
        if v:
            groups.append({"label": label, "n": len(v), "median": _pct(st.median(v)), "beat": round(sum(x > 0 for x in v) / len(v), 2)})
    out["groups"] = groups
    return out


# ----------------------------------------------------------------------------- deeper findings
# QB play quality and pedigree from nflverse, uncertainty, the path through the season, persistence,
# grade spread and examples. Pure functions over the QB-season rows (log changes) and card price
# histories, so they run the same on the database and on exported files.

NFLVERSE_STATS = "https://github.com/nflverse/nflverse-data/releases/download/stats_player/stats_player_reg_{season}.csv"
NFLVERSE_PLAYERS = "https://github.com/nflverse/nflverse-data/releases/download/players/players.csv"
MONTHS = [("Aug", 8, 0), ("Sep", 9, 0), ("Oct", 10, 0), ("Nov", 11, 0), ("Dec", 12, 0), ("Jan", 1, 1), ("Feb", 2, 1), ("Mar", 3, 1)]
OUTCOMES = [("Missed playoffs", lambda r: not r["made_playoffs"]),
            ("Lost first playoff game", lambda r: r["made_playoffs"] and r["playoff_wins"] == 0),
            ("Won a playoff game", lambda r: r["playoff_wins"] >= 1),
            ("Started the Super Bowl", lambda r: r["super_bowl"])]


def nflverse_context(fetcher=None, seasons: range = range(2020, 2026)) -> dict:
    """QB season play (EPA per play, CPOE) and pedigree (draft pick, birth date) by folded name."""
    import csv
    import io
    from cardtracker.fetcher import Fetcher
    fetcher = fetcher or Fetcher(min_interval=1.0)
    stats = {}
    for s in seasons:
        for r in csv.DictReader(io.StringIO(fetcher.get(NFLVERSE_STATS.format(season=s)).text)):
            if r.get("position") != "QB":
                continue
            num = lambda k: float(r[k]) if r.get(k) not in (None, "", "NA") else 0.0
            plays = num("attempts") + num("sacks_suffered") + num("carries")
            if plays >= 100:
                stats[f"{_fold_name(r['player_display_name'])}|{s}"] = {
                    "epa_play": round((num("passing_epa") + num("rushing_epa")) / plays, 3),
                    "cpoe": round(float(r["passing_cpoe"]), 2) if r.get("passing_cpoe") not in (None, "", "NA") else None}
    people = {}
    for r in csv.DictReader(io.StringIO(fetcher.get(NFLVERSE_PLAYERS).text)):
        if r.get("position") == "QB":
            people.setdefault(_fold_name(r["display_name"]), {
                "draft_pick": int(r["draft_pick"]) if r.get("draft_pick") not in (None, "", "NA") else None,
                "birth_date": (r.get("birth_date") or "")[:10] or None})
    return {"stats": stats, "people": people}


def enrich(rows: list[dict], ctx: dict) -> None:
    for r in rows:
        k = _fold_name(r["qb"])
        cur, prev = ctx["stats"].get(f"{k}|{r['season']}"), ctx["stats"].get(f"{k}|{r['season'] - 1}")
        r["epa_play"] = cur["epa_play"] if cur else None
        r["cpoe"] = cur["cpoe"] if cur else None
        r["epa_prev"] = prev["epa_play"] if prev else None
        p = ctx["people"].get(k, {})
        r["draft_pick"] = p.get("draft_pick")
        bd = p.get("birth_date")
        r["age"] = round((date(r["season"], 9, 1) - date.fromisoformat(bd)).days / 365.25, 1) if bd else None


def _month_median(series: list, y: int, m: int) -> float | None:
    v = [p for d, p in series if d[:7] == f"{y:04d}-{m:02d}"]
    return st.median(v) if len(v) >= 2 else None


def deep(rows: list[dict], hist: dict, g: int, seed: int = 7) -> dict:
    """Extra findings for grade g. rows: log changes (ex{g}); hist: card id -> grade label -> [(iso date, price)]."""
    import random
    key, label = f"ex{g}", f"PSA {g}"
    R = [r for r in rows if r.get(key) is not None]
    if len(R) < 15:
        return {"n": len(R)}
    med = lambda v: _pct(st.median(v)) if v else None

    # Outcome medians with a 90% range from resampling whole QBs.
    rnd = random.Random(seed)
    outcomes = []
    for name, f in OUTCOMES:
        sel = [r for r in R if f(r)]
        by: dict = defaultdict(list)
        for r in sel:
            by[r["qb"]].append(r[key])
        qbs = list(by)
        boots = sorted(st.median([x for q in (rnd.choice(qbs) for _ in qbs) for x in by[q]]) for _ in range(1000)) if qbs else []
        outcomes.append({"label": name, "n": len(sel), "qbs": len(qbs), "median": med([r[key] for r in sel]),
                         "lo": _pct(boots[50]) if boots else None, "hi": _pct(boots[949]) if boots else None,
                         "beat": round(sum(r[key] > 0 for r in sel) / len(sel), 2) if sel else None})

    # Who gets the credit: QB play vs wins vs fantasy, together; and the 2x2.
    cols = [("QB play (EPA per play)", lambda r: r.get("epa_play")), ("Win %", lambda r: r["win_pct"]),
            ("Fantasy points per game", lambda r: r["ppg"])]
    data = [([f(r) for _, f in cols], r[key]) for r in R]
    data = [(x, y) for x, y in data if None not in x]
    credit = {"n": len(data)}
    if len(data) >= 15:
        b, r2 = _ols([x for x, _ in data], [y for _, y in data])
        credit.update({"r2": round(r2, 2), "terms": [{"name": n, "per_sd": round(bi * 100, 1)} for (n, _), bi in zip(cols, b[1:])]})
        P = [r for r in R if r.get("epa_play") is not None]
        mw, me = st.median([r["win_pct"] for r in P]), st.median([r["epa_play"] for r in P])
        credit["grid"] = [{"win": wl, "play": pl, "n": len(v), "median": med(v)} for wl, wf in (("Winning", lambda r: r["win_pct"] >= mw),
                          ("Losing", lambda r: r["win_pct"] < mw)) for pl, pf in (("Good QB play", lambda r: r["epa_play"] >= me),
                          ("Poor QB play", lambda r: r["epa_play"] < me)) for v in [[r[key] for r in P if wf(r) and pf(r)]]]

    # Path through the season by outcome, monthly median vs the market, August = 0.
    def card_path(series, s):
        a0 = _month_median(series, s, 8)
        return [math.log(x / a0) if a0 and (x := _month_median(series, s + off, m)) else None for _, m, off in MONTHS]
    market_path = {}
    for s in sorted({r["season"] for r in R}):
        cols_ = list(zip(*[card_path(h.get(label) or [], s) for h in hist.values()]))
        market_path[s] = [st.median([v for v in c if v is not None]) if sum(v is not None for v in c) >= 15 else None for c in cols_]
    path = []
    for name, f in OUTCOMES:
        pts = [[] for _ in MONTHS]
        for r in R:
            if f(r) and r.get("card_id") is not None and market_path.get(r["season"]):
                for i, (v, mk) in enumerate(zip(card_path(hist.get(str(r["card_id"]), hist.get(r["card_id"], {})).get(label) or [], r["season"]),
                                                market_path[r["season"]])):
                    if v is not None and mk is not None:
                        pts[i].append(v - mk)
        path.append({"label": name, "points": [med(p) if len(p) >= 3 else None for p in pts], "n": max(len(p) for p in pts)})

    # Hype and pedigree.
    def grp(kind, name, sel):
        v = [r[key] for r in sel]
        return {"kind": kind, "label": name, "n": len(v), "median": med(v), "beat": round(sum(x > 0 for x in v) / len(v), 2) if v else None}
    start = sorted(r[f"price{g}_start"] for r in R if r.get(f"price{g}_start"))
    t1, t2 = (start[len(start) // 3], start[2 * len(start) // 3]) if start else (0, 0)
    yrs = lambda r: r["season"] - r["card_year"] if r.get("card_year") else None
    hype = [grp("Card age", "Seasons 0–1 after the rookie card", [r for r in R if yrs(r) is not None and yrs(r) <= 1]),
            grp("Card age", "Seasons 2–3", [r for r in R if yrs(r) is not None and 2 <= yrs(r) <= 3]),
            grp("Card age", "Seasons 4+", [r for r in R if yrs(r) is not None and yrs(r) >= 4]),
            grp("QB age", "Under 25", [r for r in R if r.get("age") and r["age"] < 25]),
            grp("QB age", "25–28", [r for r in R if r.get("age") and 25 <= r["age"] < 29]),
            grp("QB age", "29+", [r for r in R if r.get("age") and r["age"] >= 29]),
            grp("August price", "Cheapest third", [r for r in R if r.get(f"price{g}_start") and r[f"price{g}_start"] < t1]),
            grp("August price", "Middle third", [r for r in R if r.get(f"price{g}_start") and t1 <= r[f"price{g}_start"] < t2]),
            grp("August price", "Priciest third", [r for r in R if r.get(f"price{g}_start") and r[f"price{g}_start"] >= t2]),
            grp("Starts", "Missed 5+ starts", [r for r in R if (17 if r["season"] >= 2021 else 16) - r["starts"] >= 5]),
            grp("Starts", "13+ starts", [r for r in R if (17 if r["season"] >= 2021 else 16) - r["starts"] < 5])]

    # Persistence: this season's move against the next.
    by_qs = {(r["qb"], r["season"]): r for r in R}
    pairs = [(r, by_qs[(r["qb"], r["season"] + 1)]) for r in R if (r["qb"], r["season"] + 1) in by_qs]
    persistence = {"n": len(pairs), "pairs": [{"qb": a["qb"], "season": a["season"], "x": _pct(a[key]), "y": _pct(b[key])} for a, b in pairs]}
    if len(pairs) >= 10:
        xs, ys = [a[key] for a, _ in pairs], [b[key] for _, b in pairs]
        mx, my = st.mean(xs), st.mean(ys)
        den = math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
        persistence.update({"corr": round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den, 2) if den else None,
                            "after_beat": med([y for x, y in zip(xs, ys) if x > 0]), "after_lag": med([y for x, y in zip(xs, ys) if x <= 0])})

    # PSA 10 premium over PSA 9, preseason to March.
    premium = []
    for name, f in OUTCOMES:
        v = [math.log((r["price10_end"] / r["price9_end"]) / (r["price10_start"] / r["price9_start"])) for r in rows
             if f(r) and all(r.get(k) for k in ("price10_start", "price10_end", "price9_start", "price9_end"))]
        premium.append({"label": name, "n": len(v), "median": med(v)})

    return {"n": len(R), "qbs": len({r["qb"] for r in R}), "months": [m for m, _, _ in MONTHS], "outcomes": outcomes,
            "credit": credit, "path": path, "hype": hype, "persistence": persistence, "premium": premium}
