# Axel Analytics

Figure skating analytics site built with plain HTML, CSS and JavaScript. Nothing
to install for the website itself, and it works offline.

## Run it

Double-click `index.html`. The site opens in your browser.

Optional local server, for live reload or loading files directly:
```bash
python3 -m http.server 8000     # then open http://localhost:8000
```

## Update the data

```bash
python3 scripts/pull_protocols.py       # your scraper → data/raw/
python3 scripts/skating_parser.py       # your parser  → data/processed/results.csv
python3 scripts/build_site_data.py      # → js/data.js + js/elements.js
```
Then refresh the browser. `build_site_data.py` needs pandas (`pip install pandas`).

The build step only needs `data/processed/results.csv`, with the columns your
parser already writes (season, competition, event, rank, name, nation, tss, tes,
pcs, deductions, row_type, item, info, base_value, goe, panel_score, …).

### What the build step checks

It skips, and lists under **Data notes** on the Dashboard:
- segments that are exact copies of another segment (e.g. a cancelled event
  that re-downloaded last year's files, or RD and FD saved from the same PDF)
- segments whose skaters don't match the discipline (pairs teams in a Women file)
- free segments that don't follow their short segment (a qualifying round saved
  as the final, or files from two different events with the same name)

### Optional: exact event order
Without dates, events are ordered by their usual place in the calendar. For exact
order, add `data/processed/event_dates.csv`:
```
season,competition,date
25-26 Season,Skate America,2025-10-17
```

## Folder map

```
index.html              Page structure: header, tabs, one <section> per tab
css/theme.css           ★ All colors, fonts, radius, shadows. Restyle here
css/styles.css          Layout and components
js/app.js               Tabs, rendering, charts, prediction model
js/data.js              Generated: skaters, competitions, results
js/elements.js          Generated: element-level aggregates
js/vendor/              Chart.js (bundled for offline use)
scripts/                pull_protocols.py, skating_parser.py, build_site_data.py
data/raw/               Downloaded protocol PDFs
data/processed/         results.csv, judges_panel.csv, parse_log.csv
assets/logo.png         Logo
```

## Common customizations

| I want to…                 | Do this |
|---------------------------|---------|
| Change colors or fonts    | Edit `css/theme.css`, or use the **Customize** tab → *Export CSS* |
| Add a tab                 | Add a `<button class="tab" data-tab="x">` and `<section id="x" class="panel">` in `index.html`, then an `x()` function in `RENDER` in `js/app.js` |
| Change element categories | Edit `classify()` in `scripts/build_site_data.py` and rebuild |
| Improve predictions       | Rewrite `predict()` at the bottom of `js/app.js` (return `{ value, low, high }`) |

## Notes on the numbers
- GOE moved from ±3 to ±5 in 2018–19, so scores jump at that line (marked on charts).
  The Elements tab uses **GOE % of base value** to compare across it.
- Event placement is recomputed from segment scores. A skater who only skated
  one segment ranks after everyone who skated both.
