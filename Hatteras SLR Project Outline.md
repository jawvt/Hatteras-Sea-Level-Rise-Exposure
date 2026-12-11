# Hatteras Sea-Level-Rise Exposure Map

Project Outline

## 1. Goal

Show the total dollar value of property in Hatteras village that rising water reaches, for each year from 2025 to 2100. This measures exposure, not damage.

## 2. Study Area

Hatteras village (Census “Hatteras CDP”), Dare County, North Carolina.

## 3. Data (all free)

- Dare County parcels and 2025 assessed values
- Building footprints
- NOAA Sea Level Rise Viewer water maps (NC_Middle2, half-foot steps)
- NOAA 2022 sea-level-rise scenarios (all five) at the Hatteras tide gauge
- NOAA high-tide flooding threshold

## 4. Method

- Find each year’s rise, then pick the matching water map.
- A home counts as “affected” when water touches its building. “Any water on the parcel” is the upper bound.
- Two tiers: chronic (daily high tide) and episodic (recurring high-tide floods).
- Total the land and building value and the parcel count for each year and scenario, in 2025 dollars.

## 5. Map

- Year slider with animated water
- Parcels turn yellow (episodic) or red (chronic)
- Running “$ affected” counter and a scenario toggle
- Land/building value chart
- Click a parcel for its details

## 6. Tools

Python (geopandas, rasterio), RustGIS for checking, tippecanoe/PMTiles, MapLibre, GitHub Pages.

## 7. Steps

Set up tools → gather data → run the analysis → check the results → build the map → publish.

## 8. Caveats

- Many homes sit on pilings.
- Assessed value is not market value.
- NOAA’s maps are a screening-level “bathtub” model.
- Storm surge and erosion are not included.
