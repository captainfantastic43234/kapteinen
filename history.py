"""Henter kamphistorikk per spiller (element-summary) med lokal mellomlagring.

Brukes av build.py og backtest.py. Lagrer i cache/<liga>/<id>.json.
Spillere som ikke har spilt et minutt hentes ikke (de har ingen historikk).
"""
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")


def curl_json(url):
    for _ in range(3):
        r = subprocess.run(["curl", "-sf", "-A", "Mozilla/5.0", url], capture_output=True)
        if r.returncode == 0:
            return json.loads(r.stdout)
        time.sleep(2)
    raise RuntimeError(f"Klarte ikke å hente {url}")


def load_history(league, base, players, max_age_hours=6, workers=6):
    """Returnerer {spiller_id: [kamprad, ...]} for spillere med minutter."""
    folder = os.path.join(CACHE, league)
    os.makedirs(folder, exist_ok=True)

    def one(pid):
        path = os.path.join(folder, f"{pid}.json")
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age_hours * 3600:
            with open(path) as fh:
                return pid, json.load(fh)
        hist = curl_json(f"{base}element-summary/{pid}/")["history"]
        with open(path, "w") as fh:
            json.dump(hist, fh)
        return pid, hist

    ids = [p["id"] for p in players if p["minutes"] > 0]
    with ThreadPoolExecutor(workers) as ex:
        return dict(ex.map(one, ids))
