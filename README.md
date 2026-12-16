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
