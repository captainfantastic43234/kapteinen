"""Ukeplan for X: mandagens e-post med ferdige innlegg, klokkeslett og bilder.

Kjøres av GitHub Actions hver mandag morgen (.github/workflows/ukeplan.yml), etter build.py.
Tidspunktene er de samme som i påminnelseskalenderen (kalender.plan).

  python ukeplan.py --send                    # denne uka, sendes med MAIL_USER/MAIL_PASS (Gmail-apppassord)
  python ukeplan.py --uke 2026-12-21 --ut ut  # forhåndsvisning i mappen ut/, sender ingenting

Kapteinsvalgene som står i e-posten lagres i logg/kapteiner.json, så oppsummeringen
senere kan vise hvordan nettopp de spillerne gikk.
"""
import argparse
import html
import json
import os
import re
import shutil
import smtplib
import subprocess
import sys
import tempfile
import threading
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from kalender import OSLO, SITE, get, plan

HERE = os.path.dirname(os.path.abspath(__file__))
SITE_DIR = os.path.join(HERE, "site")
LOGG = os.path.join(HERE, "logg", "kapteiner.json")
BRUKT = os.path.join(HERE, "logg", "brukt.json")  # spiller-id -> siste runde nevnt i differensial-/budsjettinnlegg
API = "https://fantasy.premierleague.com/api/"
LINK = "captainfantastic43234.github.io/kapteinen"
CARD = SITE + "kort.html"

DAGER = ["Mandag", "Tirsdag", "Onsdag", "Torsdag", "Fredag", "Lørdag", "Søndag"]
MND = ["januar", "februar", "mars", "april", "mai", "juni", "juli", "august",
       "september", "oktober", "november", "desember"]
TITLER = {"fixtures": "Kampprogram", "diff": "Differensial", "captain": "Kapteinsvalg",
          "deadline": "Fristpåminnelse", "recap": "Oppsummering"}
FARGE = {"fixtures": "#10964a", "diff": "#7b4fd6", "captain": "#d9a400", "deadline": "#e2382c", "recap": "#1b6fd1"}


# ---------- tall og navn ----------

def f1(x):
    return f"{x:.1f}"


def pct(o):
    return f"{o:.0f}%" if o >= 10 else f"{o:.1f}%"


def price(p):
    return f"£{p['price']:.1f}m"


class Data:
    def __init__(self, boot, D, brukt):
        self.boot, self.D = boot, D
        self.brukt = brukt
        self.gws = D["gws"]
        self.team = {r["team"]: r["name"] for r in D["fixtures"]}
        self.rows = {r["team"]: r for r in D["fixtures"]}
        self.fit = [p for p in D["players"] if p["chance"] >= 75]

    def gi(self, gw):
        return self.gws.index(gw)

    def opp(self, p, i, full=True):
        cell = self.rows[p["t"]]["cells"][i]
        return " + ".join(f"{self.team[m['o']] if full else m['o']} ({'H' if m['h'] else 'A'})" for m in cell) or "no match"

    def captains(self, gw):
        i = self.gi(gw)  # samme utvalg som kort.html: chance >= 75, sortert på xP i runden
        return sorted(self.fit, key=lambda p: -p["xp"][i])[:3]

    def differential(self, gw, exclude=()):
        i = self.gi(gw)
        return max((p for p in self.fit if p["own"] < 10 and p["id"] not in exclude), key=lambda p: p["xp"][i])

    def ranked_fixtures(self, gw, n=5):
        i = self.gi(gw)
        span = self.gws[i:i + n]
        score = lambda r: sum(m["xg"] - m["xga"] for c in r["cells"][i:i + len(span)] for m in c)
        return sorted(self.D["fixtures"], key=lambda r: -score(r)), span, i


# ---------- tekstene ----------

def x_length(text):
    """Omtrentlig lengde slik X teller: lenker 23 tegn, emoji 2."""
    text = re.sub(r"\S+\.(io|com|no)\S*", "x" * 23, text)
    n = 0
    for ch in text:
        o = ord(ch)
        if o in (0xFE0F, 0x200D):
            continue
        n += 1 if o < 4352 or 8192 <= o <= 8205 or 8208 <= o <= 8223 or 8242 <= o <= 8247 else 2
    return n


def post_fixtures(d, gw):
    ranked, span, i = d.ranked_fixtures(gw)
    easy = "\n".join(f"🟢 {r['name']}: " + ", ".join("+".join(m["o"] for m in c) or "–" for c in r["cells"][i:i + 4])
                     for r in ranked[:3])
    hard = "\n".join(f"🔴 {r['name']}" for r in reversed(ranked[-3:]))
    text = f"Fixture ticker GW{span[0]}–{span[-1]} 📅\n\nEasiest:\n{easy}\n\nToughest:\n{hard}\n\nFull ticker: {LINK}"
    note = "Legg ved bildet. Lagene øverst har lettest program de neste fem rundene ifølge modellen."
    return text, note, ("fix", f"fixture-ticker-gw{span[0]}-{span[-1]}.png", f"kort.html?v=fix&gw={gw}")


def post_diff(d, gw):
    g0, g1 = d.gws[0], d.gws[-1]
    # Ikke samme spillere som i de siste fire rundenes innlegg
    fresh = [p for p in d.fit if d.brukt.get(str(p["id"]), -99) < gw - 3]
    if gw % 2 == 0:
        a = max((p for p in fresh if p["own"] < 5), key=lambda p: p["xpt"])
        b = max((p for p in fresh if p["own"] < 5 and p["price"] <= a["price"] - 0.5), key=lambda p: p["xpt"])
        text = (f"GW{g0}–{g1} differential 🎯\n\n{a['n']} ({price(a)}) is owned by just {pct(a['own'])}, "
                f"yet my model has him on {f1(a['xpt'])} xP over the next 6.\n\n"
                f"Cheaper option: {b['n']} ({price(b)}), {pct(b['own'])} owned, {f1(b['xpt'])} xP.\n\nAnyone on him?")
    else:
        a = max((p for p in fresh if p["price"] <= 6.5 and p["xpt"] >= 15), key=lambda p: p["xpt"] / p["price"])
        b = max((p for p in fresh if p["price"] <= 5.0 and p["own"] < 1 and p["id"] != a["id"]), key=lambda p: p["xpt"])
        text = (f"Need funds for your next transfer? 💸\n\n{a['n']} ({price(a)}) projects {f1(a['xpt'])} pts over the next 6 GWs. "
                f"That's the best value per million under £6.5m in my model.\n\n"
                f"{b['n']} ({price(b)}) is owned by {pct(b['own'])} and projects {f1(b['xpt'])}.\n\n#FPL")
    d.brukt[str(a["id"])] = d.brukt[str(b["id"])] = gw
    note = f"Ingen bilde. Sjekk på siden at {a['n']} og {b['n']} ikke har fått skade siden mandag (rød markering i tabellen)."
    return text, note, None


def post_captain(d, gw):
    i = d.gi(gw)
    top = d.captains(gw)
    lines = "\n".join(f"{k + 1}. {p['n']} vs {d.opp(p, i)}: {f1(p['xp'][i] * 2)} xP" for k, p in enumerate(top))
    p = top[0]
    tail = (f"{p['n']} is {pct(p['own'])} owned. Captaining anyone else is a big rank swing." if p["own"] >= 50
            else f"Only {pct(p['own'])} own {p['n']}, so he's a real rank-gainer if he hauls.")
    text = f"GW{gw} captain picks ©️\n\n{lines}\n\n{tail}\n\nWho's getting your armband? 👇"
    note = (f"Ukens viktigste innlegg. Legg ved bildet. Tallene er fra mandag, så sjekk at ingen av de tre er skadet før du poster. "
            f"Har noe endret seg, finner du ferske tall og nytt bilde her: {CARD}?gw={gw}")
    return text, note, ("cap", f"captain-picks-gw{gw}.png", f"kort.html?gw={gw}")


def post_deadline(d, gw):
    i = d.gi(gw)
    top = d.captains(gw)
    diff = d.differential(gw, exclude={p["id"] for p in top})
    text = (f"GW{gw} deadline in 2.5 hours ⏰\n\nMy model's captain: {top[0]['n']} ({f1(top[0]['xp'][i] * 2)} xP)\n"
            f"Differential captain: {diff['n']} ({pct(diff['own'])} owned): {f1(diff['xp'][i] * 2)} xP\n\n"
            f"Final checks: injury news, bench order, armband.\n\nGood luck! 🍀")
    note = "Ingen bilde. Ta en rask titt på skadenyhetene før du poster, og bytt navn hvis en av dem er ute."
    return text, note, None


def post_recap(d, gw, logg):
    picks = logg.get(str(gw), {}).get("picks")
    ev = next(e for e in d.boot["events"] if e["id"] == gw)
    pts = None
    if picks and ev["finished"]:
        live = {el["id"]: el["stats"]["total_points"] for el in get(f"{API}event/{gw}/live/")["elements"]}
        pts = [live.get(p["id"], 0) for p in picks]
    if not picks:
        text = f"GW{gw} recap 📊\n\nMy model's captain: __ (__ pts)\n\nHow did your captain do? 👇"
        note = "Fant ikke kapteinsvalgene for denne runden. Fyll inn navn og poeng selv."
        return text, note, None
    names = [p["n"] for p in picks]
    if pts:
        lines = "\n".join(f"{k + 1}. {n}: {x} pts" for k, (n, x) in enumerate(zip(names, pts)))
        best = max(range(len(pts)), key=lambda k: pts[k])
        if pts[0] >= max(pts) and pts[0] >= 6:
            verdict = f"The top pick delivered: {pts[0] * 2} pts with the armband ✅"
        elif pts[best] > pts[0]:
            verdict = f"{names[best]} was the better call this week. Honest scorecard, hits and misses."
        else:
            verdict = "A quiet week for the armband ❌ Honest scorecard, hits and misses."
        note = "Poengene er ferdige og fylt inn."
    else:
        lines = "\n".join(f"{k + 1}. {n}: __ pts" for k, n in enumerate(names))
        verdict = "[✅/❌: se tipset under]"
        note = ("Runden er ikke ferdigspilt når e-posten sendes. Fyll inn poengene fra fantasy.premierleague.com "
                "etter siste kamp. Siste linje: skriv «The top pick delivered ✅» hvis kapteinen fikk 6 poeng eller mer, "
                "ellers «Not this week ❌ Honest scorecard, hits and misses.» Byttet du kaptein i innlegget, bytt navnene her også.")
    text = f"GW{gw} recap 📊\n\nMy model's captain picks:\n{lines}\n\n{verdict}\n\nHow did your captain do? 👇"
    return text, note, None


# ---------- bilder ----------

def chrome_bin():
    for c in (os.environ.get("CHROME"), "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              shutil.which("google-chrome"), shutil.which("google-chrome-stable"),
              shutil.which("chromium"), shutil.which("chromium-browser")):
        if c and os.path.exists(c):
            return c
    sys.exit("Fant ikke Chrome for å lage bildene")


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def render_all(jobs, outdir):
    """jobs: {filnavn: sti på siden}. Lager PNG-er på 2400 x 1350."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=SITE_DIR))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    chrome = chrome_bin()
    try:
        for name, path in jobs.items():
            out = os.path.join(outdir, name)
            with tempfile.TemporaryDirectory() as prof:
                cmd = [chrome, "--headless=new", "--disable-gpu", f"--user-data-dir={prof}", "--hide-scrollbars",
                       "--window-size=1200,675", "--force-device-scale-factor=2", "--virtual-time-budget=15000",
                       f"--screenshot={out}", f"http://127.0.0.1:{srv.server_port}/{path}"]
                if sys.platform.startswith("linux"):
                    cmd.insert(1, "--no-sandbox")
                subprocess.run(cmd, check=True, capture_output=True, timeout=120)
            if os.path.getsize(out) < 60_000:
                sys.exit(f"Bildet {name} ser tomt ut")
    finally:
        srv.shutdown()


# ---------- e-posten ----------

def dato(t):
    return f"{DAGER[t.weekday()]} {t.day}. {MND[t.month - 1]}"


def subject(week_start):
    end = week_start + timedelta(days=6)
    span = (f"{week_start.day}.–{end.day}. {MND[end.month - 1]}" if week_start.month == end.month
            else f"{week_start.day}. {MND[week_start.month - 1][:3]}–{end.day}. {MND[end.month - 1][:3]}")
    return f"Kapteinen: X-plan uke {week_start.isocalendar()[1]} ({span})"


def compose(week_start, posts, made_at, outdir, preview=False):
    e = html.escape
    days = [week_start + timedelta(days=k) for k in range(7)]
    cids = {}
    parts_html, parts_txt = [], []
    for day in days:
        todays = [p for p in posts if p["t"].date() == day]
        parts_html.append(f'<h2 style="font:800 22px/1.2 Arial,sans-serif;color:#0a5a32;margin:28px 0 10px">{dato(day)}</h2>')
        parts_txt.append(f"\n=== {dato(day).upper()} ===")
        if not todays:
            parts_html.append('<p style="margin:0;color:#5b6b61">Ingen eget innlegg. Bruk 10 minutter på gode svar hos større FPL-kontoer.</p>')
            parts_txt.append("Ingen eget innlegg. Bruk 10 minutter på gode svar hos større FPL-kontoer.")
            continue
        for p in todays:
            title = f"{TITLER[p['kind']]} GW{p['gw']}"
            img = ""
            if p["image"]:
                fn = p["image"]
                cid = cids.setdefault(fn, make_msgid(domain="kapteinen")[1:-1])
                src = fn if preview else f"cid:{cid}"
                img = (f'<img src="{src}" alt="{e(title)}" width="560" style="display:block;width:100%;max-width:560px;height:auto;border-radius:10px;margin:12px 0 4px">'
                       f'<div style="font-size:13px;color:#5b6b61">Bilde: {e(fn)} (ligger også som vedlegg)</div>')
            warn = (f'<div style="color:#e2382c;font-weight:700;font-size:14px">Obs: ca. {p["len"]} tegn, X tillater 280. Kort ned litt.</div>'
                    if p["len"] > 280 else "")
            parts_html.append(
                f'<div style="border:1px solid #d6e2da;border-radius:14px;padding:16px 18px;margin:0 0 14px;background:#fff">'
                f'<div style="font:700 15px Arial,sans-serif;margin-bottom:10px"><span style="background:{FARGE[p["kind"]]};color:#fff;border-radius:6px;padding:3px 8px;margin-right:8px">kl. {p["t"]:%H:%M}</span>{e(title)}</div>'
                f'<div style="font-size:13px;color:#5b6b61;margin-bottom:6px">Kopier og post:</div>'
                f'<div style="white-space:pre-wrap;font:16px/1.45 -apple-system,Helvetica,Arial,sans-serif;background:#f4f7f5;border-left:4px solid #ffd400;border-radius:8px;padding:12px 14px;color:#111">{e(p["text"])}</div>'
                f'{warn}{img}'
                f'<p style="margin:10px 0 0;font-size:14px;color:#3d4f44">💡 {e(p["note"])}</p></div>')
            parts_txt.append(f"\nkl. {p['t']:%H:%M} · {title}\n---\n{p['text']}\n---"
                             + (f"\nBilde: {p['image']} (vedlegg)" if p["image"] else "") + f"\nTips: {p['note']}")

    intro = (f"Her er innleggene for uka. Kopier teksten, legg ved bildet der det er ett, og post på klokkeslettet. "
             f"Tallene er fra {dato(made_at).lower()} kl. {made_at:%H:%M}. Siden oppdateres hver 3. time.")
    foot = (f'Hver dag: 10 minutter med svar hos større FPL-kontoer. Tall i svaret, lenken står i bioen.<br><br>'
            f'<a href="{SITE}" style="color:#0a7a3e">Nettsiden</a> · <a href="{CARD}" style="color:#0a7a3e">Delekortet</a><br>'
            f'Påminnelsene i kalenderen din følger de samme klokkeslettene.')
    body = (f'<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head><body style="margin:0;background:#eef3ef;padding:20px 10px;font-family:Arial,sans-serif;color:#111">'
            f'<div style="max-width:620px;margin:0 auto">'
            f'<div style="background:#0a5a32;color:#fff;border-radius:16px;padding:20px 22px">'
            f'<div style="font:800 28px/1.1 Arial,sans-serif">X-plan for uka <span style="color:#ffd400">©</span></div>'
            f'<div style="margin-top:8px;font-size:15px;color:#d7efdf">{e(intro)}</div></div>'
            + "".join(parts_html) +
            f'<p style="margin:28px 0 0;font-size:14px;color:#3d4f44">{foot}</p></div></body></html>')
    text = intro + "\n" + "\n".join(parts_txt) + f"\n\nHver dag: 10 minutter med svar hos større FPL-kontoer.\n{SITE}\n"

    msg = EmailMessage()
    msg["Subject"] = subject(week_start)
    msg.set_content(text)
    msg.add_alternative(body, subtype="html")
    html_part = msg.get_payload()[1]
    for fn, cid in cids.items():
        with open(os.path.join(outdir, fn), "rb") as fh:
            html_part.add_related(fh.read(), "image", "png", cid=f"<{cid}>", filename=fn)
    for fn in cids:
        with open(os.path.join(outdir, fn), "rb") as fh:
            msg.add_attachment(fh.read(), maintype="image", subtype="png", filename=fn)
    return msg, body


def send(msg):
    user = os.environ.get("MAIL_USER", "").strip()
    pw = re.sub(r"\s", "", os.environ.get("MAIL_PASS", ""))  # apppassordet vises med mellomrom hos Google
    if not user or not pw:
        sys.exit("MAIL_USER og MAIL_PASS mangler (GitHub-hemmeligheter)")
    # Sjekk formatet uten å skrive ut verdiene (loggene er offentlige)
    problems = []
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", user):
        problems.append(f"MAIL_USER ser ikke ut som en e-postadresse ({len(user)} tegn)")
    if not re.fullmatch(r"[a-z]{16}", pw):
        problems.append(f"MAIL_PASS ser ikke ut som et apppassord på 16 små bokstaver ({len(pw)} tegn uten mellomrom)")
    if problems:
        sys.exit("\n".join(problems))
    msg["From"] = formataddr(("Kapteinen", user))
    msg["To"] = os.environ.get("MAIL_TO", "").strip() or user
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
            s.login(user, pw)
            s.send_message(msg)
    except (smtplib.SMTPAuthenticationError, smtplib.SMTPServerDisconnected):
        sys.exit("Gmail godtok ikke innloggingen. MAIL_USER må være hele Gmail-adressen, og MAIL_PASS må være "
                 "et apppassord laget på den samme Google-kontoen.")


# ---------- hovedprogram ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uke", help="mandagen i uka (ÅÅÅÅ-MM-DD); standard er denne uka")
    ap.add_argument("--ut", help="mappe for forhåndsvisning (sender ikke)")
    ap.add_argument("--send", action="store_true", help="send e-posten")
    ap.add_argument("--test", action="store_true", help="merk e-posten [TEST] og lagre ingenting i logg/")
    a = ap.parse_args()

    now = datetime.now(OSLO)
    week_start = date.fromisoformat(a.uke) if a.uke else (now - timedelta(days=now.weekday())).date()
    if week_start.weekday() != 0:
        sys.exit("--uke må være en mandag")
    start = datetime(week_start.year, week_start.month, week_start.day, tzinfo=OSLO)
    end = start + timedelta(days=7)

    boot = get(API + "bootstrap-static/")
    fixtures = get(API + "fixtures/")
    with open(os.path.join(SITE_DIR, "data", "pl.json"), encoding="utf-8") as fh:
        d = Data(boot, json.load(fh), json.load(open(BRUKT, encoding="utf-8")) if os.path.exists(BRUKT) else {})
    logg = json.load(open(LOGG, encoding="utf-8")) if os.path.exists(LOGG) else {}

    items = [x for x in plan(boot, fixtures, start.astimezone(timezone.utc) - timedelta(days=7)) if start <= x[0] < end]
    if not items:
        print("Ingen innlegg denne uka. Sender ikke noe.")
        return

    makers = {"fixtures": post_fixtures, "diff": post_diff, "captain": post_captain, "deadline": post_deadline}
    posts, jobs = [], {}
    for t, kind, gw in items:
        text, note, image = post_recap(d, gw, logg) if kind == "recap" else makers[kind](d, gw)
        if image:
            jobs[image[1]] = image[2]
        if kind == "captain":
            logg[str(gw)] = {"picks": [{"id": p["id"], "n": p["n"]} for p in d.captains(gw)],
                             "fra": f"ukeplan {week_start}"}
        posts.append({"t": t, "kind": kind, "gw": gw, "text": text, "note": note,
                      "image": image[1] if image else None, "len": x_length(text)})

    outdir = a.ut or tempfile.mkdtemp()
    os.makedirs(outdir, exist_ok=True)
    render_all(jobs, outdir)
    msg, body = compose(week_start, posts, now, outdir, preview=bool(a.ut))

    for p in posts:
        flag = "  <-- for langt" if p["len"] > 280 else ""
        print(f"{p['t']:%a %d.%m %H:%M}  GW{p['gw']:<3} {p['kind']:<9} {p['len']:>3} tegn{flag}")
    if a.ut:
        with open(os.path.join(outdir, "ukeplan.html"), "w", encoding="utf-8") as fh:
            fh.write(body)
        with open(os.path.join(outdir, "ukeplan.eml"), "wb") as fh:
            fh.write(bytes(msg))
        print("Forhåndsvisning:", os.path.join(outdir, "ukeplan.html"))
    if a.test:
        msg.replace_header("Subject", "[TEST] " + msg["Subject"])
    if a.send:
        send(msg)
        print("E-post sendt:", msg["Subject"])
    if a.send and not a.test:
        # Bare kapteinsvalg som faktisk er sendt ut, lagres (brukes i oppsummeringene)
        os.makedirs(os.path.dirname(LOGG), exist_ok=True)
        with open(LOGG, "w", encoding="utf-8") as fh:
            json.dump(dict(sorted(logg.items(), key=lambda kv: int(kv[0]))), fh, ensure_ascii=False, indent=1)
        with open(BRUKT, "w", encoding="utf-8") as fh:
            json.dump(d.brukt, fh, indent=1)


if __name__ == "__main__":
    main()
