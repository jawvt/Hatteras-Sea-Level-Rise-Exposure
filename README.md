# Sea-Level Rise Exposure — Hatteras Village, NC

**Live map: https://jawvt.github.io/Hatteras-Sea-Level-Rise-Exposure/**

Open-source exposure analysis and static web map for Hatteras village, NC (Census "Hatteras CDP",
Dare County). For each year 2025–2100 and each of the five 2022 NOAA/interagency sea-level
scenarios, it reports the total assessed value (land + building, Jan 1 2025 revaluation) and the
number of parcels reached by water. It measures exposure only: there are no depth-damage curves.

**The web map shows high tide only**: where the average daily high tide (MHHW plus the projected
rise) reaches each year. It does not show storm surge or minor high-tide flooding, so real flooding
reaches more property, sooner. The analysis files also hold a minor-flood tier (high tide plus
NOAA's minor high-tide-flood threshold), which the map does not display.

## Read before using

- **Screening model.** This uses NOAA's "bathtub" method: water spreads to every connected place
  lower than the water level. It leaves out storm surge, waves, erosion, wind tides and rain.
- **Homes on pilings.** Many Hatteras houses are raised. Water touching a building's footprint
  does not mean water inside it.
- **Assessed ≠ market value.** Values are Dare County's Jan 1, 2025 assessments, not sale prices
  or losses.
- **Ground heights** come from 2020 lidar and can be off by a few inches. That is enough to move
  a parcel by a few years.

## Repository

- `scripts/01_…07_*.py`: the pipeline, one script per layer. Outputs go to `data/processed/`
  (not committed), with logs in `logs/` and a check map for each layer in `maps/`.
- `site/`: the static web map (MapLibre GL JS, PMTiles, Chart.js, vendored in `site/lib/`).
  `scripts/07_web_map.py` builds `site/data/`.
- `tests/`: pytest checks (`python -m pytest -q` from the repo root).
- `DATA_SOURCES.md`: every dataset's URL, download date and license.

## Run the map locally

```sh
conda env create -f environment.yml   # once
conda activate hatteras-slr
python scripts/serve_site.py          # then open http://localhost:8000/
```

The server supports HTTP range requests, which PMTiles needs (GitHub Pages supports them too).
