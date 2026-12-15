"""Backtest: hvor godt treffer modellen på runder den ikke har sett?

Kjør:  python3 backtest.py            (begge ligaer, standardparametre + sammenligning)
       python3 backtest.py --tune     (søker etter bedre parametre)
Krever at cache/ er fylt (build.py gjør det).
"""
import itertools
import json
import math
import os
import sys

from model import Model, DEFAULT

HERE = os.path.dirname(os.path.abspath(__file__))
FIRST_CUTOFF = 5   # trenger noen runder med data før vi spår


def load(league):
    boot = json.load(open(os.path.join(HERE, "cache", f"{league}_boot.json")))
    fix = json.load(open(os.path.join(HERE, "cache", f"{league}_fix.json")))
    folder = os.path.join(HERE, "cache", league)
    hist = {int(f[:-5]): json.load(open(os.path.join(folder, f))) for f in os.listdir(folder)}
    return boot, fix, hist


def targets(hist, fix_by_id, c):
    """Alle spillere med kamp i runde c: (pid, lag, [(motstander, hjemme)], faktiske poeng)."""
    out = []
    for pid, rows in hist.items():
        rr = [r for r in rows if r["round"] == c]
        if not rr:
            continue
        f = fix_by_id[rr[0]["fixture"]]
        team = f["team_h"] if rr[0]["was_home"] else f["team_a"]
        out.append((pid, team, [(r["opponent_team"], r["was_home"]) for r in rr],
                    sum(r["total_points"] for r in rr)))
    return out


def baseline_preds(hist, c, kind):
    pred = {}
    for pid, rows in hist.items():
        rr = sorted((r for r in rows if r["round"] < c), key=lambda r: r["round"])
        if kind == "form":
            rr = rr[-4:]
        pred[pid] = sum(r["total_points"] for r in rr) / len(rr) if rr else 0.0
    return pred


def score(pairs_by_round):
    allp = [p for rnd in pairs_by_round for p in rnd]
    n = len(allp)
    mae = sum(abs(p - a) for p, a in allp) / n
    mp = sum(p for p, _ in allp) / n; ma = sum(a for _, a in allp) / n
    cov = sum((p - mp) * (a - ma) for p, a in allp)
    sp = math.sqrt(sum((p - mp) ** 2 for p, _ in allp)); sa = math.sqrt(sum((a - ma) ** 2 for _, a in allp))
    corr = cov / (sp * sa) if sp and sa else 0
    cap = sum(max(rnd)[1] for rnd in pairs_by_round) / len(pairs_by_round)
    top10 = sum(sum(a for _, a in sorted(rnd, reverse=True)[:10]) / 10 for rnd in pairs_by_round) / len(pairs_by_round)
    bias = mp - ma
    return {"mae": mae, "corr": corr, "cap": cap, "top10": top10, "bias": bias, "n": n}


def run(league, params, data=None, rounds=None):
    boot, fix, hist = data or load(league)
    fix_by_id = {f["id"]: f for f in fix}
    last = max(r["round"] for rows in hist.values() for r in rows)
    rounds = rounds or range(FIRST_CUTOFF, last + 1)
    res = []
    for c in rounds:
        if params in ("ppg", "form"):
            bp = baseline_preds(hist, c, params)
            res.append([(bp.get(pid, 0.0), act) for pid, _, _, act in targets(hist, fix_by_id, c)])
            continue
        m = Model(boot, fix, hist, c, params)
        res.append([(m.predict(pid, team, matches), act) for pid, team, matches, act in targets(hist, fix_by_id, c)])
    return score(res)


def fmt(name, s):
    return (f"{name:28} MAE {s['mae']:.3f}  korrelasjon {s['corr']:.3f}  kaptein {s['cap']:.2f}  "
            f"topp-10 {s['top10']:.2f}  skjevhet {s['bias']:+.2f}")


def fit_calibration(league, params, data):
    """Lineær kalibrering per posisjon: faktisk ≈ a·(spilletid) + k·prognose."""
    boot, fix, hist = data
    fb = {f["id"]: f for f in fix}
    last = max(r["round"] for rows in hist.values() for r in rows)
    sums = {}
    p0 = {**params, "calib": None}
    for c in range(FIRST_CUTOFF, last + 1):
        m = Model(boot, fix, hist, c, p0)
        for pid, team, matches, act in targets(hist, fb, c):
            r = m.rates.get(pid)
            if not r:
                continue
            x1, x2 = r["p_play"] * len(matches), m.predict(pid, team, matches)
            s = sums.setdefault(str(r["pos"]), [0.0] * 5)
            s[0] += x1 * x1; s[1] += x1 * x2; s[2] += x2 * x2; s[3] += x1 * act; s[4] += x2 * act
    calib = {}
    for pos, (s11, s12, s22, s1y, s2y) in sums.items():
        det = s11 * s22 - s12 * s12
        a = (s1y * s22 - s2y * s12) / det
        k = (s2y * s11 - s1y * s12) / det
        calib[pos] = [round(a, 3), round(k, 3)]
    return calib


V1_LIKE = {"half_life": math.inf, "half_life_min": math.inf, "ppg_blend": 0.0, "prior_games": 5.0}

if __name__ == "__main__":
    tune = "--tune" in sys.argv
    for league in ("pl", "es"):
        data = load(league)
        print(f"\n== {league.upper()}")
        for name, p in (("Snittpoeng hittil", "ppg"), ("Form (siste 4)", "form"),
                        ("v1-lignende modell", V1_LIKE), ("v2 standard", DEFAULT)):
            print(fmt(name, run(league, p, data)))
        if tune:
            grid = {
                "half_life": [3, 6, 12, math.inf],
                "half_life_min": [1.5, 3, 6],
                "prior_min": [270, 450, 900],
                "ppg_blend": [0.0, 0.2, 0.4],
                "xg_weight": [0.4, 0.7] if league == "pl" else [0.6],
            }
            best = []
            for combo in itertools.product(*grid.values()):
                p = dict(zip(grid.keys(), combo))
                s = run(league, p, data)
                best.append((s["mae"], -s["corr"], p, s))
            best.sort(key=lambda x: (x[0], x[1]))
            for mae, _, p, s in best[:5]:
                print(fmt("tunet", s), p)
