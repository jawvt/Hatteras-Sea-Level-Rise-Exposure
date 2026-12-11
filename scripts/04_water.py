"""Layer 4 — NOAA SLR Viewer inundation polygons (NC_Middle2), 0-10 ft above MHHW in 0.5-ft steps.

Input : data/raw/noaa_slr_nc_middle2/NC_Middle2_slr_final_dist.gpkg
        data/processed/01_study_area.parquet, data/processed/03_parcels.parquet (for the clip area)
Output: data/processed/04_water.parquet  one dissolved (multi)polygon per step, EPSG:6347
        maps/04_water.png

Decisions (approved 2026-12-10):
  * Only the hydrologically connected layers ("_slr_"); unconnected low-lying areas ("_low_") are left out.
  * Datum: the layers are labelled "NAD83" (EPSG:4269) but NOAA's DEM metadata states NAD83(2011),
    so they are read as EPSG:6318 with no shift.
  * Clip area: CDP plus all selected parcels, buffered 100 m.
"""
import re

import geopandas as gpd
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib import cm, colors
from shapely.geometry import box

from common import MAPS, PROCESSED, RAW, fix_geometries, get_logger, log_rows, to_analysis_crs

GPKG = RAW / "noaa_slr_nc_middle2" / "NC_Middle2_slr_final_dist.gpkg"
SA = PROCESSED / "01_study_area.parquet"
PARCELS = PROCESSED / "03_parcels.parquet"
OUT = PROCESSED / "04_water.parquet"
PNG = MAPS / "04_water.png"
FT = 0.3048

log = get_logger("04_water")
study_area = gpd.read_parquet(SA).geometry.iloc[0]
parcels = gpd.read_parquet(PARCELS)
aoi = study_area.union(parcels.union_all()).buffer(100)
aoi_6318 = gpd.GeoSeries([aoi], crs=parcels.crs).to_crs("EPSG:6318")
bbox = tuple(aoi_6318.total_bounds)
log.info("Clip area: CDP + parcels + 100 m = %.3f km2; bbox (EPSG:6318) %s", aoi.area / 1e6,
         [round(v, 6) for v in bbox])


def step_ft(name: str) -> float:
    a, b = re.search(r"_slr_(\d+)_(\d)ft$", name).groups()
    return int(a) + int(b) / 10


layers = sorted((n for n in gpd.list_layers(GPKG)["name"] if "_slr_" in n), key=step_ft)
log.info("Connected-water layers: %d (%s ... %s)", len(layers), layers[0], layers[-1])
assert [step_ft(n) for n in layers] == [i / 2 for i in range(21)], "expected 0-10 ft in 0.5-ft steps"

rows = []
for name in layers:
    g = gpd.read_file(GPKG, layer=name, bbox=bbox)
    n_read = len(g)
    # Cut the huge sound/ocean polygons to the bbox before repairing them (much faster).
    g["geometry"] = g.geometry.clip_by_rect(*bbox)
    g = g[~g.geometry.is_empty]
    g = fix_geometries(g, log, name)
    g = g.set_crs("EPSG:6318", allow_override=True)
    g = to_analysis_crs(g, log, name)
    water = g.union_all().intersection(aoi)
    log_rows(log, f"{name}: read bbox -> clip -> dissolve", n_read, 1)
    rows.append({"step_ft": step_ft(name), "step_m": round(step_ft(name) * FT, 4), "layer": name,
                 "area_km2_aoi": water.area / 1e6, "area_km2_cdp": water.intersection(study_area).area / 1e6,
                 "geometry": water})

water = gpd.GeoDataFrame(rows, geometry="geometry", crs=parcels.crs)
prev = water.geometry.shift(1)
water["lost_from_prev_m2"] = [0.0 if p is None else p.difference(c).area for p, c in zip(prev, water.geometry)]
log.info("Water by step:\n%s", water[["step_ft", "area_km2_cdp", "area_km2_aoi", "lost_from_prev_m2"]]
         .round(3).to_string(index=False))
log.info("Largest area in a lower step but not the next (clipping slivers): %.1f m2",
         water["lost_from_prev_m2"].max())
water.drop(columns="lost_from_prev_m2").to_parquet(OUT)
log.info("Wrote %s (%d steps)", OUT.relative_to(OUT.parents[2]), len(water))

# ---- simple layer map -------------------------------------------------------
norm = colors.Normalize(vmin=0, vmax=10)
cmap = colors.LinearSegmentedColormap.from_list("water", ["#08306b", "#2171b5", "#6baed6", "#deebf7"])
fig, ax = plt.subplots(figsize=(8, 8))
clip_cdp = gpd.GeoSeries([study_area], crs=water.crs)
for _, r in water.sort_values("step_ft", ascending=False).iterrows():
    gpd.GeoSeries([r.geometry.intersection(study_area)], crs=water.crs).plot(
        ax=ax, color=cmap(norm(r.step_ft)), linewidth=0)
clip_cdp.plot(ax=ax, facecolor="none", edgecolor="#1f3b5c", linewidth=1.2, linestyle="--")
sm = cm.ScalarMappable(norm=norm, cmap=cmap)
cb = fig.colorbar(sm, ax=ax, fraction=0.035, pad=0.02, ticks=range(0, 11))
cb.set_label("Lowest water level (ft above MHHW) that reaches the area", fontsize=8.5)
cb.ax.invert_yaxis()
ax.set_title("04 · Ocean-connected water, 0–10 ft above MHHW (NOAA SLR Viewer)", fontsize=12.5, loc="left")
ax.text(0.01, 0.99, "White = still dry at 10 ft\nDashed line = Hatteras CDP", transform=ax.transAxes,
        va="top", fontsize=8.5)
ax.set_axis_off()
ax.set_aspect("equal")
fig.text(0.01, 0.01,
         "Source: NOAA Office for Coastal Management, Sea Level Rise Viewer data, NC_Middle2 (connected inundation, "
         "0.5-ft steps;\nDEM from 2020 lidar, NAD83(2011)/NAVD88). CRS: EPSG:6347 (NAD83(2011) / UTM 18N).",
         fontsize=7, color="#444")
fig.tight_layout(rect=(0, 0.04, 1, 1))
fig.savefig(PNG, dpi=200)
log.info("Wrote %s", PNG.relative_to(PNG.parents[1]))
