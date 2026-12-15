"""Poengmodell v2 for Fantasy (Premier League og Eliteserien).

Modellen bruker bare kamper spilt før `cutoff`, så den kan backtestes
på tidligere runder uten å se fasiten.

Byggesteiner:
- Lagstyrke: angrep og forsvar fra mål (og xG der det finnes), med vekt på
  nylige kamper og justert for hvor sterke motstanderne var.
- Spilletid: hvor ofte spilleren har spilt og spilt 60+ min i siste kamper.
- Spillerrater per 90: mål, målgivende, bonus, redninger, kort og defensive
  bidrag, trukket mot posisjonssnittet når utvalget er lite.
- Blanding med spillerens egne poeng per kamp, som fanger opp straffer,
  dødballer og annet de enkle ratene ikke ser.
"""
import math

GOAL_PTS = {1: 6, 2: 6, 3: 5, 4: 4}
CS_PTS = {1: 4, 2: 4, 3: 1, 4: 0}
ASSIST_PTS = 3
DC_THRESHOLD = {2: 10, 3: 12, 4: 12}

DEFAULT = {
    "half_life": 6.0,      # runder, for spillerrater og lagstyrke
    "half_life_min": 3.0,  # runder, for spilletid
    "prior_min": 450.0,    # minutter med posisjonssnitt i ratene
    "prior_games": 4.0,    # kamper med ligasnitt i lagstyrken
    "xg_weight": 0.6,      # andel xG vs faktiske mål (kun der xG finnes)
    "ppg_blend": 0.3,      # andel av spillerens egne poeng per kamp
}


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def decay(age, half_life):
    return 1.0 if not half_life or half_life == math.inf else 0.5 ** (age / half_life)


def poisson_floor_div(lam, k):
    """E[floor(X / k)] for X ~ Poisson(lam)."""
    if lam <= 0:
        return 0.0
    e, term = 0.0, math.exp(-lam)
    for x in range(int(lam * 3 + 15)):
        e += term * (x // k)
        term *= lam / (x + 1)
    return e


class Model:
    def __init__(self, boot, fixtures, hist, cutoff, params=None):
        self.p = {**DEFAULT, **(params or {})}
        self.cutoff = cutoff
        self.boot = boot
        self.players = {e["id"]: e for e in boot["elements"]}
        self.has_xg = "expected_goals" in boot["elements"][0]
        self.has_dc = "defensive_contribution" in boot["elements"][0]
        self.fix_by_id = {f["id"]: f for f in fixtures}
        self._team_ratings(fixtures, hist)
        self._player_rates(hist)

    # ---------- lagstyrke ----------
    def _team_ratings(self, fixtures, hist):
        P, H, c = self.p, self.p["half_life"], self.cutoff
        done = [f for f in fixtures if f["finished"] and f["event"] and f["event"] < c
                and f["team_h_score"] is not None]
        # Lag-xG per kamp fra spillernes kamprader
        xg = {}
        if self.has_xg:
            for rows in hist.values():
                for r in rows:
                    if r["round"] < c and r["minutes"] > 0:
                        f = self.fix_by_id.get(r["fixture"])
                        if f:
                            team = f["team_h"] if r["was_home"] else f["team_a"]
                            xg[(f["id"], team)] = xg.get((f["id"], team), 0.0) + num(r["expected_goals"])
        wx = P["xg_weight"] if self.has_xg else 0.0

        games = []  # (vekt, lag, motstander, mål for, hjemme)
        for f in done:
            w = decay(c - 1 - f["event"], H)
            for team, opp, gf, home in ((f["team_h"], f["team_a"], f["team_h_score"], True),
                                        (f["team_a"], f["team_h"], f["team_a_score"], False)):
                eff = (1 - wx) * gf + wx * xg.get((f["id"], team), gf)
                games.append((w, team, opp, eff, home))

        teams = {t["id"] for t in self.boot["teams"]}
        if not games:
            self.home_avg, self.away_avg = 1.5, 1.2
            self.att = {t: 1.0 for t in teams}; self.dfn = {t: 1.0 for t in teams}
            return
        sw = sum(g[0] for g in games)
        self.home_avg = sum(g[0] * g[3] for g in games if g[4]) / max(1e-9, sum(g[0] for g in games if g[4]))
        self.away_avg = sum(g[0] * g[3] for g in games if not g[4]) / max(1e-9, sum(g[0] for g in games if not g[4]))
        att = {t: 1.0 for t in teams}
        dfn = {t: 1.0 for t in teams}
        pg = P["prior_games"]
        for _ in range(4):  # justerer for motstandernes styrke
            na, da, nd, dd = {}, {}, {}, {}
            for w, t, o, gf, home in games:
                base = self.home_avg if home else self.away_avg
                na[t] = na.get(t, 0) + w * gf
                da[t] = da.get(t, 0) + w * base * dfn[o]
                nd[o] = nd.get(o, 0) + w * gf
                dd[o] = dd.get(o, 0) + w * base * att[t]
            att = {t: (na.get(t, 0) + pg) / (da.get(t, 0) + pg) for t in teams}
            dfn = {t: (nd.get(t, 0) + pg) / (dd.get(t, 0) + pg) for t in teams}
        self.att, self.dfn = att, dfn

    def expected_goals(self, home_team, away_team):
        lh = self.home_avg * self.att[home_team] * self.dfn[away_team]
        la = self.away_avg * self.att[away_team] * self.dfn[home_team]
        return lh, la

    # ---------- spillerrater ----------
    def _player_rates(self, hist):
        P, c = self.p, self.cutoff
        H, Hm = P["half_life"], P["half_life_min"]
        raw = {}
        for pid, rows in hist.items():
            if pid not in self.players:
                continue
            rows = [r for r in rows if r["round"] < c]
            if not rows:
                continue
            last_round = max(r["round"] for r in rows)
            s = {"min": 0, "g": 0, "a": 0, "bonus": 0, "saves": 0, "yc": 0, "pts": 0, "apps": 0,
                 "dc_hit": 0, "dc_n": 0, "w_play": 0, "w_60": 0, "w_all": 0, "w_min": 0, "w_minp": 0}
            pos = self.players[pid]["element_type"]
            for r in rows:
                age = c - 1 - r["round"]
                wm = decay(age, Hm)
                s["w_all"] += wm
                if r["minutes"] > 0:
                    s["w_play"] += wm
                    s["w_min"] += wm * r["minutes"]; s["w_minp"] += wm
                if r["minutes"] >= 60:
                    s["w_60"] += wm
                if r["minutes"] <= 0:
                    continue
                w = decay(age, H)
                m = r["minutes"]
                g, a = r["goals_scored"], r["assists"]
                if self.has_xg:
                    g = (1 - P["xg_weight"]) * g + P["xg_weight"] * num(r["expected_goals"])
                    a = (1 - P["xg_weight"]) * a + P["xg_weight"] * num(r["expected_assists"])
                s["min"] += w * m; s["g"] += w * g; s["a"] += w * a
                s["bonus"] += w * r["bonus"]; s["saves"] += w * r["saves"]
                s["yc"] += w * r["yellow_cards"]; s["pts"] += w * r["total_points"]; s["apps"] += w
                if self.has_dc and pos in DC_THRESHOLD and m >= 60:
                    s["dc_n"] += w
                    s["dc_hit"] += w * (r.get("defensive_contribution", 0) >= DC_THRESHOLD[pos])
            s["pos"], s["last_round"] = pos, last_round
            raw[pid] = s

        # Posisjonssnitt som utgangspunkt for små utvalg
        prior = {}
        for pos in (1, 2, 3, 4):
            ss = [s for s in raw.values() if s["pos"] == pos and s["min"] > 0]
            mins = sum(s["min"] for s in ss) or 1
            dcn = sum(s["dc_n"] for s in ss) or 1
            prior[pos] = {k: sum(s[k] for s in ss) / mins * 90 for k in ("g", "a", "bonus", "saves", "yc")}
            prior[pos]["dc"] = sum(s["dc_hit"] for s in ss) / dcn
            prior[pos]["ppa"] = sum(s["pts"] for s in ss) / max(1e-9, sum(s["apps"] for s in ss))

        pm = P["prior_min"]
        self.rates = {}
        for pid, s in raw.items():
            pr = prior[s["pos"]]
            denom = (s["min"] + pm) / 90
            r = {k: (s[k] + pr[k] * pm / 90) / denom for k in ("g", "a", "bonus", "saves", "yc")}
            r["dc"] = (s["dc_hit"] + pr["dc"] * 3) / (s["dc_n"] + 3)
            k_apps = pm / 90
            r["ppa"] = (s["pts"] + pr["ppa"] * k_apps) / (s["apps"] + k_apps)
            r["p_play"] = s["w_play"] / s["w_all"] if s["w_all"] else 0
            r["p60"] = s["w_60"] / s["w_all"] if s["w_all"] else 0
            r["mins"] = s["w_min"] / s["w_minp"] if s["w_minp"] else 0
            r["pos"] = s["pos"]
            self.rates[pid] = r

    # ---------- prognose ----------
    def predict(self, pid, team, matches, avail=1.0):
        """matches: liste av (motstander, hjemme) i én runde. Returnerer forventede poeng."""
        r = self.rates.get(pid)
        if not r or not matches:
            return 0.0
        P, pos = self.p, r["pos"]
        pp, p6 = r["p_play"] * avail, r["p60"] * avail
        mf = r["mins"] / 90
        total = 0.0
        for opp, home in matches:
            lh, la = self.expected_goals(team, opp) if home else self.expected_goals(opp, team)
            lam_for, lam_ag = (lh, la) if home else (la, lh)
            side = self.home_avg if home else self.away_avg
            avg = (self.home_avg + self.away_avg) / 2
            scale = self.dfn[opp] * side / avg          # motstanderens forsvar + hjemmefordel
            opp_att = self.att[opp] * (self.away_avg if home else self.home_avg) / avg

            x = pp + p6
            x += pp * mf * scale * (r["g"] * GOAL_PTS[pos] + r["a"] * ASSIST_PTS)
            x += p6 * math.exp(-lam_ag) * CS_PTS[pos]
            if pos in (1, 2):
                x -= p6 * poisson_floor_div(lam_ag, 2)
            if pos == 1:
                x += pp * poisson_floor_div(r["saves"] * mf * opp_att, 3)
            if self.has_dc and pos in DC_THRESHOLD:
                x += p6 * r["dc"] * 2
            x += pp * mf * r["bonus"] * (0.7 + 0.3 * scale)
            x -= pp * mf * r["yc"]

            # Spillerens egne poeng per kamp, justert for kampens vanskelighetsgrad
            if pos >= 3:
                adj = scale
            else:
                avg_cs = math.exp(-avg * self.dfn[team])
                adj = min(1.5, math.exp(-lam_ag) / avg_cs) if avg_cs else 1.0
            own = pp * r["ppa"] * (0.75 + 0.25 * adj)
            b = P["ppg_blend"]
            xp = (1 - b) * x + b * own
            a, k = (P.get("calib") or {}).get(str(pos), (0.0, 1.0))
            total += max(0.0, a * pp + k * xp)
        return total
