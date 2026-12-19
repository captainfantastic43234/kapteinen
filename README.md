# Kapteinen

Fantasy Premier League-verktøy (engelsk og norsk): kapteinsforslag, kampprogram og poengprognoser for de neste seks rundene.

- `build.py` henter data fra FPL-API-et og skriver `site/data/pl.json`
- `model.py` er poengmodellen, `backtest.py` måler hvor godt den treffer
- `params.json` har modellens parametre
- `site/` er nettsiden

Siden bygges og publiseres automatisk hver 3. time av GitHub Actions (`.github/workflows/oppdater.yml`).

Kjør lokalt:

```
python3 build.py
python3 -m http.server 8765 --directory site
```

## Påminnelseskalender

`kalender.py` lager `site/paaminnelser.ics` ut fra de ekte FPL-fristene. Abonner på
`webcal://captainfantastic43234.github.io/kapteinen/paaminnelser.ics` i en kalenderapp,
så flyttes og fjernes påminnelsene automatisk når kamper flyttes.

## Ukeplan på e-post

`ukeplan.py` sender hver mandag morgen en e-post med ukas X-innlegg: ferdig engelsk tekst,
klokkeslett (de samme som i kalenderen) og bildene vedlagt. Kjøres av `.github/workflows/ukeplan.yml`.
Trenger GitHub-hemmelighetene `MAIL_USER` (Gmail-adresse) og `MAIL_PASS` (apppassord), og
eventuelt `MAIL_TO` hvis e-posten skal til en annen adresse.
Forhåndsvisning lokalt: `python3 ukeplan.py --uke 2026-12-21 --ut ut`.
`logg/` husker kapteinsvalgene og spillerne som er foreslått, så oppsummeringene stemmer og forslagene ikke gjentas.
