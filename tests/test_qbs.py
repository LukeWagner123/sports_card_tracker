"""The QB study on a tiny league: two QBs, one wins and one loses, cards move accordingly."""
from datetime import date, timedelta

from cardtracker import games
from cardtracker.analytics import qbs
from cardtracker.db import connect, init_db


def _schedule():
    lines = ["game_id,season,game_type,week,gameday,home_team,away_team,home_score,away_score,home_qb_name,away_qb_name,spread_line"]
    d = date(2022, 9, 11)
    for wk in range(1, 13):
        # WIN (QB Winner) beats LOS (QB Loser) every week; both were expected to be even.
        lines.append(f"2022_{wk:02d}_LOS_WIN,2022,REG,{wk},{d + timedelta(days=7 * wk)},WIN,LOS,30,10,Winner Guy II,Loser Guy,0")
    lines.append("2022_19_X_WIN,2022,WC,19,2023-01-14,WIN,X,24,20,Winner Guy II,Someone,3")
    return "\n".join(lines) + "\n"


def test_winner_card_beats_loser_card_and_counts_playoffs():
    c = connect(":memory:")
    init_db(c)
    games._save_games(c, games.nfl_games_from_schedule(_schedule()))
    c.execute("INSERT INTO players (id, name, sport, debut_season) VALUES (1, 'Winner Guy', 'football', 2021), "
              "(2, 'Loser Guy', 'football', 2021), (3, 'Market Filler', 'football', 2020)")
    c.execute("INSERT INTO cards (id, player_id, year, set_name, card_number) VALUES (1, 1, 2021, 'Prizm', '1'), "
              "(2, 2, 2021, 'Prizm', '2')")
    for i in range(3, 20):     # a flat market of other cards
        c.execute("INSERT INTO cards (id, player_id, year, set_name, card_number) VALUES (?, 3, 2020, 'Prizm', ?)", (i, str(i)))
    day = date(2022, 8, 1)
    while day <= date(2023, 3, 31):
        after = day > date(2022, 9, 10)
        rows = [(1, 100.0 * (2 if after else 1)), (2, 100.0 * (0.5 if after else 1))] + [(i, 50.0) for i in range(3, 20)]
        for cid, p in rows:
            for grade in (10, 9):
                c.execute("INSERT INTO price_snapshots (card_id, grader, grade, price_usd, snapshot_date, source) "
                          "VALUES (?, 'PSA', ?, ?, ?, 'cardhedge')", (cid, grade, p, day.isoformat()))
        day += timedelta(days=3)
    out = qbs.build(c, seasons=range(2022, 2023))
    rows = {r["qb"]: r for r in out["rows"]}
    w, l = rows["Winner Guy II"], rows["Loser Guy"]
    assert w["win_pct"] == 1.0 and l["win_pct"] == 0.0 and w["playoff_wins"] == 1 and w["made_playoffs"]
    assert round(w["ex10"]) == 100 and round(l["ex10"]) == -50        # % vs a flat market
    assert abs(w["exp_win_pct"] - 0.5) < 0.01                          # pick'em spreads
    assert "Winner Guy II" in out["coverage"]["with_prizm"]


def test_deep_findings_shapes_and_credit():
    """20 synthetic QB-seasons where the card follows QB play, not wins: QB play gets the credit."""
    import math
    rows, hist = [], {}
    for i in range(20):
        epa = -0.2 + i * 0.02
        win = 0.5 + (0.3 if i % 2 else -0.3)                  # wins unrelated to play
        rows.append({"qb": f"QB {i % 7}", "season": 2022 + i % 3, "team": "T", "starts": 15, "win_pct": win, "ppg": 15.0 + (i % 5),
                     "made_playoffs": i % 3 == 0, "playoff_wins": 1 if i % 6 == 0 else 0, "super_bowl": False,
                     "card_id": i, "card_year": 2020, "age": 24 + i % 8, "epa_play": epa,
                     "ex10": math.log(1 + epa * 3), "price10_start": 50 + i, "price10_end": 60, "price9_start": 10, "price9_end": 11})
        hist[str(i)] = {"PSA 10": [(f"{2022 + i % 3}-08-1{d}", 50.0) for d in range(5)]}
    out = qbs.deep(rows, hist, 10)
    terms = {t["name"]: t["per_sd"] for t in out["credit"]["terms"]}
    assert terms["QB play (EPA per play)"] > abs(terms["Win %"])
    assert [o["label"] for o in out["outcomes"]][0] == "Missed playoffs" and len(out["path"]) == 4
    assert out["months"][0] == "Aug" and {h["kind"] for h in out["hype"]} >= {"Card age", "QB age", "August price"}
