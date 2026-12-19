"""Lager en abonnerbar kalender (.ics) med påminnelser om X-innlegg, ut fra de ekte FPL-fristene.

Kjøres av GitHub Actions hver 3. time sammen med build.py og publiseres som
site/paaminnelser.ics. Kalendere som abonnerer på adressen, flytter påminnelsene
når kamper flyttes, og fjerner dem som ikke gjelder lenger.
"""
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

OSLO = ZoneInfo("Europe/Oslo")
SITE = "https://captainfantastic43234.github.io/kapteinen/"
CARD = SITE + "kort.html"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "site", "paaminnelser.ics")
KEEP_PAST = timedelta(days=14)  # beholder nylige påminnelser, så historikken ikke forsvinner med en gang
START = datetime(2026, 12, 16, tzinfo=timezone.utc)  # første dag med påminnelser


def get(url):
    r = subprocess.run(["curl", "-sf", "-A", "Mozilla/5.0", url], capture_output=True, check=True)
    return json.loads(r.stdout)


def utc(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def at(day, hh, mm):
    """Lokal Oslo-tid på en gitt dato."""
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=OSLO)


TEXT = {
    "fixtures": ("Kampprogram GW{gw}", "Post innlegget om kampprogram (lettest og tyngst de neste rundene). Hent tallene fra Fixture ticker på siden."),
    "diff": ("Differensial / budsjettkjøp GW{gw}", "Post en differensial eller et budsjettkjøp. Se «Tips for GW{gw}» øverst på siden."),
    "captain": ("Kapteinsvalg GW{gw} (med bilde)", "Ukens viktigste innlegg. 1) Åpne kortet og ta skjermbilde: " + CARD + " 2) Post topp 3 kapteiner med bildet og spør følgerne hvem de velger."),
    "deadline": ("Fristpåminnelse GW{gw}", "Kort innlegg: «GW{gw} deadline in 2.5 hours ⏰», pluss siste skadenyheter. Sjekk at kapteinsvalget fortsatt stemmer."),
    "recap": ("Oppsummering GW{gw}", "Hvordan gikk modellens kaptein i GW{gw}? Post resultatet ærlig, også hvis den bommet. Det bygger tillit."),
}


def plan(boot, fixtures, since):
    """Alle planlagte innlegg fra og med `since`, som (tidspunkt i Oslo-tid, type, runde)."""
    events = [e for e in boot["events"] if utc(e["deadline_time"]) > since - timedelta(days=4)]
    last_kick = {}
    for f in fixtures:
        if f["event"] and f["kickoff_time"]:
            last_kick[f["event"]] = max(last_kick.get(f["event"], f["kickoff_time"]), f["kickoff_time"])

    items = []  # (tidspunkt, type, gw)
    prev_end = since - timedelta(days=7)
    for e in events:
        gw = e["id"]
        dl = utc(e["deadline_time"]).astimezone(OSLO)
        # Kapteinsvalg: kvelden før ved helgefrist, samme dag kl. 12 ved kveldsfrist
        cap = at(dl - timedelta(days=1), 19, 30) if dl.hour < 15 else at(dl, 12, 0)
        reminder = dl - timedelta(hours=2, minutes=30)
        cand = [
            (at(dl - timedelta(days=3), 19, 30), "fixtures"),
            (at(dl - timedelta(days=2), 19, 30), "diff"),
            (cap, "captain"),
            (reminder, "deadline"),
        ]
        for t, kind in cand:
            # Ikke før forrige runde er ferdigspilt (kaptein og frist tas alltid med)
            if t >= since and (kind in ("captain", "deadline") or t > prev_end + timedelta(hours=12)):
                items.append((t, kind, gw))
        end = utc(last_kick.get(gw, e["deadline_time"])).astimezone(OSLO)
        recap = at(end + timedelta(days=1), 19, 30)
        nxt = next((x for x in events if x["id"] == gw + 1), None)
        if recap >= since and (not nxt or recap < utc(nxt["deadline_time"]).astimezone(OSLO) - timedelta(days=1)):
            items.append((recap, "recap", gw))
        prev_end = end

    # Fjern dubletter på samme tidspunkt, behold den viktigste
    rank = {"captain": 0, "deadline": 1, "recap": 2, "fixtures": 3, "diff": 4}
    seen, final = set(), []
    for t, kind, gw in sorted(items, key=lambda x: (x[0], rank[x[1]])):
        if t not in seen:
            seen.add(t)
            final.append((t, kind, gw))
    return final


def main():
    boot = get("https://fantasy.premierleague.com/api/bootstrap-static/")
    fixtures = get("https://fantasy.premierleague.com/api/fixtures/")
    now = datetime.now(timezone.utc)
    final = plan(boot, fixtures, max(now - KEEP_PAST, START))

    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Kapteinen//X-paaminnelser//NO",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "X-WR-CALNAME:Kapteinen X",
             "X-WR-TIMEZONE:Europe/Oslo", "REFRESH-INTERVAL;VALUE=DURATION:PT3H", "X-PUBLISHED-TTL:PT3H"]

    def esc(s):
        return s.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")

    for t, kind, gw in final:
        title, desc = TEXT[kind]
        start = t.astimezone(timezone.utc)
        lines += [
            "BEGIN:VEVENT",
            f"UID:kapteinen-{kind}-gw{gw}@kapteinen",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{start.strftime('%Y%m%dT%H%M%SZ')}",
            f"DTEND:{(start + timedelta(minutes=15)).strftime('%Y%m%dT%H%M%SZ')}",
            f"SUMMARY:{esc('📣 X: ' + title.format(gw=gw))}",
            f"DESCRIPTION:{esc(desc.format(gw=gw) + chr(10) + chr(10) + 'Siden: ' + SITE)}",
            f"URL:{SITE}",
            "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{esc('Tid for å poste: ' + title.format(gw=gw))}",
            "TRIGGER:PT0M", "END:VALARM",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    with open(OUT, "w", encoding="utf-8", newline="\r\n") as fh:
        fh.write("\n".join(lines) + "\n")

    print(f"Kalender: {len(final)} påminnelser → {OUT}")


if __name__ == "__main__":
    main()
