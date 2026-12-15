"""Henter data fra Fantasy-API-ene og lager poengprognoser med modell v2.

Kjør:  python3 build.py
Skriver site/data/pl.json og site/data/es.json.
Parametre og kalibrering leses fra params.json (lages med backtest.py).
"""
import json
import os
from datetime import datetime, timezone

from history import curl_json, load_history
from model import Model
import backtest

LEAGUES = {
    "pl": {"name": "Premier League", "base": "https://fantasy.premierleague.com/api/"},
    # Eliteserien støttes av modellen, men er slått av foreløpig:
    # "es": {"name": "Eliteserien", "base": "https://fantasy.eliteserien.no/api/"},
}
HORIZON = 6
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "site", "data")
CACHE = os.path.join(HERE, "cache")


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def availability(p, i):
    """Sannsynlighet for å være tilgjengelig i runde nr. i fremover (0 = neste)."""
    chance = p.get("chance_of_playing_next_round")
    if chance is None:
        chance = 100 if p["status"] == "a" else 0
    av = chance / 100
    if p["status"] == "s":
        return 0.0 if i == 0 else 1.0
    if av < 1 and p["status"] in ("i", "d"):
        return av + (1 - av) * min(1.0, i / 4) * 0.6
    return av


def difficulty(d):
    return 1 if d < -1.0 else 2 if d < -0.35 else 3 if d < 0.35 else 4 if d < 1.0 else 5


def build(key, params):
    cfg = LEAGUES[key]
    boot = curl_json(cfg["base"] + "bootstrap-static/")
    fixtures = curl_json(cfg["base"] + "fixtures/")
    with open(os.path.join(CACHE, f"{key}_boot.json"), "w") as fh:
        json.dump(boot, fh)
    with open(os.path.join(CACHE, f"{key}_fix.json"), "w") as fh:
        json.dump(fixtures, fh)
    hist = load_history(key, cfg["base"], boot["elements"])

    events = boot["events"]
    nxt = next((e for e in events if e.get("is_next")), None)
    cur = next((e for e in events if e.get("is_current")), None)
    start_gw = nxt["id"] if nxt else len(events) + 1
    gws = list(range(start_gw, min(start_gw + HORIZON, len(events) + 1))) if nxt else []

    model = Model(boot, fixtures, hist, start_gw, params)
    playing = {f["team_h"] for f in fixtures} | {f["team_a"] for f in fixtures}
    teams = [t for t in boot["teams"] if t["id"] in playing]
    tmap = {t["id"]: t for t in teams}

    upcoming = {t["id"]: {gw: [] for gw in gws} for t in teams}
    for f in fixtures:
        if f["event"] in gws and not f["finished"]:
            upcoming[f["team_h"]][f["event"]].append((f["team_a"], True))
            upcoming[f["team_a"]][f["event"]].append((f["team_h"], False))

    fixture_grid = []
    for t in teams:
        row = {"team": t["short_name"], "name": t["name"], "cells": [], "score": 0.0}
        for gw in gws:
            cell = []
            for opp, home in upcoming[t["id"]][gw]:
                lh, la = model.expected_goals(t["id"], opp) if home else model.expected_goals(opp, t["id"])
                gf, ga = (lh, la) if home else (la, lh)
                cell.append({"o": tmap[opp]["short_name"], "h": home, "d": difficulty(ga - gf),
                             "xg": round(gf, 2), "xga": round(ga, 2)})
                row["score"] += gf - ga
            row["cells"].append(cell)
        row["score"] = round(row["score"], 2)
        fixture_grid.append(row)
    fixture_grid.sort(key=lambda r: -r["score"])

    out_players = []
    for p in boot["elements"]:
        if p["team"] not in tmap or p.get("removed"):
            continue
        by_gw = [round(model.predict(p["id"], p["team"], upcoming[p["team"]][gw], availability(p, i)), 2)
                 for i, gw in enumerate(gws)]
        r = model.rates.get(p["id"], {})
        chance = p.get("chance_of_playing_next_round")
        if chance is None:
            chance = 100 if p["status"] == "a" else 0
        out_players.append({
            "id": p["id"], "n": p["web_name"], "full": f'{p["first_name"]} {p["second_name"]}',
            "t": tmap[p["team"]]["short_name"], "pos": p["element_type"], "price": p["now_cost"] / 10,
            "own": num(p["selected_by_percent"]), "pts": p["total_points"], "min": p["minutes"],
            "g": p["goals_scored"], "a": p["assists"], "cs": p["clean_sheets"], "bonus": p["bonus"],
            "form": num(p["form"]), "ppg": num(p["points_per_game"]),
            "xg": round(num(p.get("expected_goals")), 2) if model.has_xg else None,
            "xa": round(num(p.get("expected_assists")), 2) if model.has_xg else None,
            "p60": round(r.get("p60", 0) * 100), "status": p["status"], "news": p.get("news") or "",
            "chance": chance, "xp": by_gw, "xpt": round(sum(by_gw), 1), "next": by_gw[0] if by_gw else 0,
        })
    out_players.sort(key=lambda x: (-x["xpt"], -x["pts"]))

    # Backtest på sesongen så langt, vises på siden
    data = (boot, fixtures, hist)
    bt = backtest.run(key, params, data)
    base = backtest.run(key, "ppg", data)
    last_round = max((rr["round"] for rows in hist.values() for rr in rows), default=0)
    test = {"rounds": max(0, last_round - backtest.FIRST_CUTOFF + 1), "mae": round(bt["mae"], 2),
            "corr": round(bt["corr"], 2), "base_mae": round(base["mae"], 2),
            "base_corr": round(base["corr"], 2), "n": bt["n"]}

    return {
        "league": key, "name": cfg["name"],
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "current_gw": cur["id"] if cur else None, "gws": gws,
        "deadline": nxt["deadline_time"] if nxt else None,
        "has_xg": model.has_xg, "season_over": not gws, "test": test,
        "players": out_players, "fixtures": fixture_grid,
    }


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(CACHE, exist_ok=True)
    with open(os.path.join(HERE, "params.json")) as fh:
        all_params = json.load(fh)
    for key in LEAGUES:
        data = build(key, all_params.get(key))
        with open(os.path.join(OUT, f"{key}.json"), "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
        t = data["test"]
        print(f'{data["name"]}: {len(data["players"])} spillere, runder {data["gws"]}, '
              f'backtest {t["rounds"]} runder MAE {t["mae"]} (snittmodell {t["base_mae"]})')
