# Delhi NCR Cyber Fraud Map

Author: RawNuke. Copyright (c) 2026 RawNuke. All rights reserved.

This folder holds an interactive map of 274 cyber fraud incidents in Delhi NCR that were reported in the news or in police and government statements between April 2021 and December 2026. The live map is at https://rawnuke.github.io/delhi-ncr-cyber-fraud-map/ and the same page opens from `index.html` in a browser. The map draws its own district outlines, and the "Street map" switch adds a street background when the page has internet access.

## Where the Data Comes From

Each file in `data/raw` was collected by searching news outlets and official releases with Exa and the Claude Code web search. Every record carries the address of the article it came from, and `official_stats.json` holds 203 published figures (Parliament replies, NCRB tables and police statements) with their sources.

The folder `data/coding` holds a second reading of every source article. `CODEBOOK.md` sets out the fields, and the four `coded_*.json` files record for each incident the places a report names (where the accused came from, where SIM cards and bank accounts came from, where a victim's money was traced), the setting of each raid, who the callers pretended to be, how they made contact, the victim's age and how long the fraud lasted.

Metro station positions in `data/metro_lines.json` come from Wikidata. Per-person rates use 2011 Census populations from the Primary Census Abstract.

## How to Rebuild

Type the commands below in Terminal from this folder, in this order. Each Google answer is saved in the project's `data/live/cache` or in a cache file in `data`, so a second run makes few or no new calls, and every call is counted in `data/live/budget.json` against the project's limit.

1. `build_data.py` merges the raw files, places each incident with the Google Geocoding API (falling back to OpenStreetMap) and finds the clusters. A rebuild without the key reuses the saved answers and puts every dot in the same place.
2. `analyse_places.py` asks Google Places what surrounds each incident and a set of random built-up points.
3. `camouflage_places.py` searches Google Places for listed call centres around the same points.
4. `deep_analysis.py` runs the second round of tests (the fraud chain, the site and loss equations, the metro lines and the comparison of news reports with official counts) and places the linked places named in the coded reports. It looks places up with OpenStreetMap first and with Google only when OpenStreetMap finds nothing.
5. `build_data.py` once more, so the page picks up every result.

```bash
GOOGLE_MAPS_API_KEY="$(security find-generic-password -s maps-experiment-google-maps-key -w)" python3 build_data.py
```

```bash
GOOGLE_MAPS_API_KEY="$(security find-generic-password -s maps-experiment-google-maps-key -w)" python3 analyse_places.py
```

```bash
GOOGLE_MAPS_API_KEY="$(security find-generic-password -s maps-experiment-google-maps-key -w)" python3 camouflage_places.py
```

```bash
GOOGLE_MAPS_API_KEY="$(security find-generic-password -s maps-experiment-google-maps-key -w)" python3 deep_analysis.py
```

```bash
python3 build_data.py
```

The written findings shown on the page live in `data/findings.json`.
