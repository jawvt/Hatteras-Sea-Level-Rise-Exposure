"""Layer 4b — exact (unrounded) first-wet water height for every ~3 m pixel, and fine water polygons.

For each pixel this finds the lowest water level (ft above MHHW, 1983-2001 epoch) at which
ocean-connected water reaches it: the higher of its ground height and the lowest "spill" level
along any path from today's water (a priority flood). It is then checked against, and kept
inside, NOAA's own half-foot connected maps.

Inputs : NOAA SLR Viewer depth rasters, NC_Middle2, 0-10 ft (cloud-optimised GeoTIFFs; only the
         Hatteras window is downloaded to data/raw/noaa_slr_depth_nc_middle2/)
         data/processed/04_water.parquet (half-foot polygons, for the clip area check)
Outputs: data/processed/04b_first_wet_ft.tif   exact first-wet height per pixel (EPSG:6318 grid)
         data/processed/04b_water_fine.parquet water polygons every 0.1 ft, 0-10 ft (EPSG:6347)
         maps/04b_water_exact.png

Decisions (approved 2026-12-10): exact heights instead of 0.5-ft rounding (R), water drawn every
0.1 ft for the web map (S). Ground height above MHHW = 10 ft - depth on NOAA's 10-ft depth raster,
so it uses NOAA's own DEM and MHHW surface.
"""
import heapq
import os

import geopandas as gpd
import matplotlib.pyplot as plt
import numpy as np
import rasterio
from matplotlib import colors
from rasterio.features import shapes
from rasterio.windows import Window, from_bounds
from shapely.geometry import shape
from shapely.ops import unary_union

from common import MAPS, PROCESSED, RAW, get_logger, log_rows

URL = "https://coast.noaa.gov/slrdata/Depth_Rasters/NC/NC_Middle2_slr_depth_{}ft.tif"
RAWDIR = RAW / "noaa_slr_depth_nc_middle2"
OUT_TIF = PROCESSED / "04b_first_wet_ft.tif"
OUT_FINE = PROCESSED / "04b_water_fine.parquet"
PNG = MAPS / "04b_water_exact.png"
FT = 0.3048
STEPS = [i / 2 for i in range(21)]
BUFFER_M = 1000          # extra margin so paths around the clip area are traced
FINE_STEP = 0.1

log = get_logger("04b_water_exact")
os.environ.setdefault("GDAL_HTTP_USERAGENT", "Mozilla/5.0")
RAWDIR.mkdir(parents=True, exist_ok=True)

water05 = gpd.read_parquet(PROCESSED / "04_water.parquet")
parcels = gpd.read_parquet(PROCESSED / "03_parcels.parquet")
sa = gpd.read_parquet(PROCESSED / "01_study_area.parquet").geometry.iloc[0]
aoi = sa.union(parcels.union_all()).buffer(100)                 # same clip area as layer 4
bbox = gpd.GeoSeries([aoi.buffer(BUFFER_M)], crs=parcels.crs).to_crs("EPSG:6318").total_bounds


def tag(step):
    return f"{int(step)}_{int(round((step % 1) * 10))}"


# ---- download the window of each depth raster (once) ---------------------------------
arrays = {}
for s in STEPS:
    local = RAWDIR / f"NC_Middle2_slr_depth_{tag(s)}ft_hatteras.tif"
    if not local.exists():
        with rasterio.open("/vsicurl/" + URL.format(tag(s))) as src:
            w = from_bounds(*bbox, transform=src.transform).round_offsets().round_lengths()
            data = src.read(1, window=w)
            prof = src.profile | {"height": w.height, "width": w.width,
                                  "transform": src.window_transform(w), "driver": "GTiff",
                                  "compress": "deflate", "tiled": True}
            prof.pop("blockxsize", None), prof.pop("blockysize", None)
            prof |= {"blockxsize": 256, "blockysize": 256}
            with rasterio.open(local, "w", **prof) as dst:
                dst.write(data, 1)
        log.info("Downloaded window %s (%d x %d)", local.name, w.width, w.height)
    with rasterio.open(local) as src:
        a = src.read(1, masked=True)
        if s == 0:
            transform, crs, shape_ = src.transform, src.crs, a.shape
        assert src.transform == transform and a.shape == shape_, "depth windows must share one grid"
    arrays[s] = a
log.info("Grid: %d x %d pixels, CRS %s, pixel %.7f deg", shape_[1], shape_[0], crs.to_string(), transform.a)

# NOAA's first connected step per pixel (NaN = not reached by 10 ft)
k = np.full(shape_, np.nan)
for s in reversed(STEPS):
    k[~arrays[s].mask] = s
for s in STEPS[1:]:
    assert not (~arrays[s - 0.5].mask & arrays[s].mask).any(), f"step {s} does not contain step {s - 0.5}"
log.info("NOAA steps are nested (every pixel wet at a step is wet at all higher steps)")

# Ground height above MHHW from the 10-ft depth raster (ocean-flattened water reads as ~102 m deep)
d10 = arrays[10.0]
H = np.where(d10.mask, np.inf, 10.0 - d10.filled(0) / FT)
seed = ~arrays[0.0].mask
log.info("Pixels: %d total, %d wet at 0 ft (seeds), %d reachable by 10 ft", H.size, int(seed.sum()),
         int(np.isfinite(H).sum()))


# ---- priority flood: lowest water level that reaches each pixel -------------------------------
def priority_flood(H, seed, diagonal):
    E = np.full(H.shape, np.inf)
    E[seed] = 0.0
    heap = [(0.0, int(i)) for i in np.flatnonzero(seed)]
    heapq.heapify(heap)
    nr, nc = H.shape
    Hf, Ef = H.ravel(), E.ravel()
    nb = [(-1, 0), (1, 0), (0, -1), (0, 1)] + ([(-1, -1), (-1, 1), (1, -1), (1, 1)] if diagonal else [])
    while heap:
        e, i = heapq.heappop(heap)
        if e > Ef[i]:
            continue
        r, c = divmod(i, nc)
        for dr, dc in nb:
            rr, cc = r + dr, c + dc
            if 0 <= rr < nr and 0 <= cc < nc:
                j = rr * nc + cc
                h = Hf[j]
                if h == np.inf:
                    continue
                ne = e if e > h else h
                if ne < Ef[j]:
                    Ef[j] = ne
                    heapq.heappush(heap, (ne, j))
    return E


def agreement(E):
    """Share of pixels whose traced height rounds UP to NOAA's first connected step."""
    reach = np.isfinite(k)
    up = np.where(E <= 0, 0.0, np.ceil(np.round(E / 0.5, 9)) * 0.5)
    same = reach & np.isfinite(E) & (up == k)
    return same.sum() / reach.sum(), reach


results = {}
for diag in (False, True):
    E = priority_flood(H, seed, diag)
    share, reach = agreement(E)
    results[diag] = (share, E)
    log.info("Priority flood, %s-connected: %.2f%% of reachable pixels match NOAA's half-foot step",
             "8" if diag else "4", 100 * share)
diag = max(results, key=lambda d: results[d][0])
share, E = results[diag]
log.info("Using %s-connectivity (best agreement with NOAA)", "8" if diag else "4")

# Keep every pixel inside NOAA's interval (k-0.5, k]; k = 0 -> 0.
n_reach = int(np.isfinite(k).sum())
lo = np.where(k == 0, 0.0, k - 0.5 + 1e-6)
fw = np.where(np.isfinite(k), np.clip(np.where(np.isfinite(E), E, k), lo, k), np.nan)
low_out = np.isfinite(k) & np.isfinite(E) & (E < lo - 1e-9)
high_out = np.isfinite(k) & (~np.isfinite(E) | (E > k + 1e-9))
log.info("Clamped into NOAA's interval: %d pixels traced lower, %d traced higher/unreached (of %d)",
         int(low_out.sum()), int(high_out.sum()), n_reach)
log_rows(log, "pixels with an exact first-wet height", n_reach, int(np.isfinite(fw).sum()))

prof = {"driver": "GTiff", "height": shape_[0], "width": shape_[1], "count": 1, "dtype": "float32",
        "crs": crs, "transform": transform, "nodata": np.nan, "compress": "deflate", "tiled": True}
with rasterio.open(OUT_TIF, "w", **prof) as dst:
    dst.write(fw.astype("float32"), 1)
log.info("Wrote %s", OUT_TIF.relative_to(OUT_TIF.parents[2]))

# ---- fine water polygons every 0.1 ft ------------------------------------------------------
aoi_6318 = gpd.GeoSeries([aoi], crs=parcels.crs).to_crs("EPSG:6318").iloc[0]
levels = np.round(np.arange(0, 10 + 1e-9, FINE_STEP), 1)
rows = []
for lv in levels:
    m = np.isfinite(fw) & (fw <= lv + 1e-9)
    polys = [shape(g) for g, v in shapes(m.astype("uint8"), mask=m, transform=transform, connectivity=8)]
    geom = unary_union(polys).intersection(aoi_6318) if polys else None
    rows.append({"level_ft": float(lv), "geometry": geom})
fine = gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:6318").to_crs(parcels.crs)
fine["area_km2_cdp"] = fine.geometry.intersection(sa).area / 1e6
fine.to_parquet(OUT_FINE)
log.info("Wrote %s (%d levels, every %.1f ft)", OUT_FINE.name, len(fine), FINE_STEP)

# consistency with the half-foot polygons: area at each half foot should match
cmp = fine[fine["level_ft"].isin(STEPS)].merge(water05[["step_ft", "area_km2_cdp"]], left_on="level_ft",
                                                right_on="step_ft", suffixes=("_fine", "_noaa"))
cmp["diff_pct"] = 100 * (cmp["area_km2_cdp_fine"] - cmp["area_km2_cdp_noaa"]) / cmp["area_km2_cdp_noaa"]
log.info("Water area in CDP, fine raster vs NOAA polygons at each half foot:\n%s",
         cmp[["level_ft", "area_km2_cdp_fine", "area_km2_cdp_noaa", "diff_pct"]].round(3).to_string(index=False))

# ---- simple layer map ---------------------------------------------------------------------------
cmap = colors.LinearSegmentedColormap.from_list("water", ["#08306b", "#2171b5", "#6baed6", "#deebf7"])
fig, ax = plt.subplots(figsize=(8, 8))
ext = (transform.c, transform.c + transform.a * shape_[1], transform.f + transform.e * shape_[0], transform.f)
sa_6318 = gpd.GeoSeries([sa], crs=parcels.crs).to_crs("EPSG:6318")
im = ax.imshow(np.ma.masked_invalid(fw), extent=ext, cmap=cmap, vmin=0, vmax=10, interpolation="nearest")
sa_6318.plot(ax=ax, facecolor="none", edgecolor="#1f3b5c", linewidth=1.2, linestyle="--")
b = sa_6318.total_bounds
ax.set_xlim(b[0] - 0.002, b[2] + 0.002)
ax.set_ylim(b[1] - 0.002, b[3] + 0.002)
ax.set_aspect(1 / np.cos(np.radians(35.22)))
cb = fig.colorbar(im, ax=ax, fraction=0.035, pad=0.02, ticks=range(0, 11))
cb.set_label("Exact water level (ft above MHHW) that first reaches the pixel", fontsize=8.5)
cb.ax.invert_yaxis()
ax.set_title("04b · Exact first-wet water height (connected), 0–10 ft", fontsize=12.5, loc="left")
ax.text(0.01, 0.99, "White = not reached by 10 ft\nDashed line = Hatteras CDP", transform=ax.transAxes,
        va="top", fontsize=8.5)
ax.set_axis_off()
fig.text(0.01, 0.01,
         "Source: NOAA OCM Sea Level Rise Viewer depth rasters, NC_Middle2 (2020 lidar DEM, NAD83(2011)/NAVD88); "
         "connectivity traced by priority flood\nand kept within NOAA's half-foot maps. Displayed in EPSG:6318 "
         "(analysis polygons in EPSG:6347).", fontsize=7, color="#444")
fig.tight_layout(rect=(0, 0.04, 1, 1))
fig.savefig(PNG, dpi=200)
log.info("Wrote %s", PNG.relative_to(PNG.parents[1]))
