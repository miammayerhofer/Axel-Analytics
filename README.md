# Axel Analytics

Figure skating analytics site built with plain HTML, CSS and JavaScript.

## How to Run

```bash
# Pull additional protocols if not already saved
python3 scripts/pull_protocols.py
# Parse PDFs into dataframes
python3 scripts/skating_parser.py data/raw --out data/processed
# Build data to be used in the website
python3 scripts/build_site_data.py
```

## Folder map

```
index.html              Page structure: header, tabs, one <section> per tab
css/theme.css           All colors, fonts, radius, shadows
css/styles.css          Layout and components
js/app.js               Tabs, rendering, charts, prediction model
js/data.js              Generated: skaters, competitions, results
js/elements.js          Generated: element-level aggregates
js/vendor/              Chart.js (bundled for offline use)
scripts/                pull_protocols.py, skating_parser.py, build_site_data.py
data/raw/               Downloaded PDFs
data/processed/         results.csv, judges_panel.csv, parse_log.csv
assets/logo.png         Logo
```