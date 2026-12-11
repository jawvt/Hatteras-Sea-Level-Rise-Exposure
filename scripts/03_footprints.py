"""Layer 3 — building footprints and each parcel's main building.

Inputs : data/raw/fema_usa_structures/usa_structures_hatteras_bbox.geojson  (FEMA USA Structures)
         data/raw/ms_buildings/ms_032012120.csv.gz                          (Microsoft Global ML Building Footprints)
         data/processed/02_parcels.parquet
Outputs: data/processed/03_footprints.parquet   footprints assigned to a lot (EPSG:6347)
         data/processed/03_parcels.parquet      02_parcels + lot_id, main building link, no_footprint flag
         maps/03_footprints.png

Decisions (approved 2026-12-09):
  * Sources: Microsoft first; FEMA USA Structures only on lots with no Microsoft footprint.
    FEMA footprints in Hatteras sit ~5 m west / ~2 m north of the buildings (rooftops traced from
    off-nadir 2021 imagery), so FEMA is shifted by the median offset to Microsoft, measured here
    from same-building pairs. Microsoft agrees with the parcel lines (best-fit shift 0 m).
  * Datum: WGS 84 treated as NAD83(2011) (PROJ default, no shift).
  * Lot = distinct parcel ground polygon (condo / boat-slip units stacked on one lot share it).
  * Each footprint is assigned to the lot it overlaps most.
  * Main building = the lot's largest assigned footprint >= 20 m2.
  * Lots with a building value but no footprint: flagged no_footprint; the exposure step will use
    "any water on parcel" for them.
"""
import gzip
import json

import geopandas as gpd
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from shapely.geometry import shape

from common import MAPS, PROCESSED, RAW, fix_geometries, get_logger, log_rows, to_analysis_crs

FEMA = RAW / "fema_usa_structures" / "usa_structures_hatteras_bbox.geojson"
MS = RAW / "ms_buildings" / "ms_032012120.csv.gz"
PARCELS = PROCESSED / "02_parcels.parquet"
SA = PROCESSED / "01_study_area.parquet"
OUT_FP = PROCESSED / "03_footprints.parquet"
OUT_PARCELS = PROCESSED / "03_parcels.parquet"
PNG = MAPS / "03_footprints.png"
MIN_MAIN_M2 = 20.0
FEMA_COLS = ["BUILD_ID", "UUID", "OCC_CLS", "PRIM_OCC", "SQMETERS", "HEIGHT", "IMAGE_DATE", "VAL_METHOD"]

log = get_logger("03_footprints")
parcels = gpd.read_parquet(PARCELS)
study_area = gpd.read_parquet(SA).geometry.iloc[0]
log.info("Read %s: %d parcels", PARCELS.name, len(parcels))

# ---- lots: distinct ground polygons ------------------------------------------
key = parcels.geometry.normalize().to_wkb()
parcels["lot_id"] = pd.factorize(key)[0] + 1
lots = (parcels.dissolve("lot_id", aggfunc={"bldg_value": "sum", "pin": "count"})
        .rename(columns={"pin": "n_parcels"}).reset_index())
log_rows(log, "parcels -> distinct ground lots", len(parcels), len(lots))


def assign_to_lots(fp: gpd.GeoDataFrame, label: str) -> gpd.GeoDataFrame:
    """Give each footprint the lot_id of the lot it overlaps most; drop footprints on no lot."""
    n = len(fp)
    ov = gpd.overlay(fp[["fp_id", "geometry"]], lots[["lot_id", "geometry"]], how="intersection",
                     keep_geom_type=True)
    ov["ov_m2"] = ov.area
    best = ov.sort_values("ov_m2", ascending=False).drop_duplicates("fp_id")[["fp_id", "lot_id", "ov_m2"]]
    out = fp.merge(best, on="fp_id", how="inner")
    log_rows(log, f"{label}: assign to lot of largest overlap", n, len(out))
    split = ov.groupby("fp_id").size()
    log.info("%s: %d footprints overlap more than one lot", label, int((split > 1).sum()))
    return out


# ---- Microsoft (primary) -----------------------------------------------------
with gzip.open(MS, "rt") as fh:
    rows = [json.loads(line) for line in fh]
ms = gpd.GeoDataFrame([r["properties"] for r in rows], geometry=[shape(r["geometry"]) for r in rows],
                      crs="EPSG:4326")
log.info("Read %s: %d footprints (whole quadkey tile)", MS.name, len(ms))
ms = fix_geometries(ms, log, "Microsoft")
ms = to_analysis_crs(ms, log, "Microsoft")
n = len(ms)
ms = ms[ms.intersects(study_area.buffer(200))]
log_rows(log, "Microsoft: within 200 m of study area", n, len(ms))
ms["source"] = "Microsoft"
ms["fp_id"] = [f"M{i:05d}" for i in range(len(ms))]
ms = ms.rename(columns={"height": "ms_height"})[["fp_id", "source", "ms_height", "geometry"]]

# ---- FEMA (fallback, offset-corrected) -----------------------------------------
fema = gpd.read_file(FEMA)[FEMA_COLS + ["geometry"]]
log.info("Read %s: %d footprints, CRS %s", FEMA.name, len(fema), fema.crs.to_string())
fema = fix_geometries(fema, log, "FEMA")
fema = to_analysis_crs(fema, log, "FEMA")
fema["IMAGE_DATE"] = pd.to_datetime(fema["IMAGE_DATE"], unit="ms").dt.date.astype(str)
fema["source"] = "FEMA"
fema["fp_id"] = "F" + fema["BUILD_ID"].astype(str)
assert fema["fp_id"].is_unique

# Same-building pairs: nearest Microsoft centroid within 10 m, area ratio 0.7-1.4.
pairs = gpd.sjoin_nearest(fema.set_geometry(fema.centroid)[["fp_id", "geometry"]],
                          ms.set_geometry(ms.centroid)[["fp_id", "geometry"]],
                          max_distance=10, lsuffix="f", rsuffix="m").drop_duplicates("fp_id_f")
fa = fema.set_index("fp_id").geometry
ma = ms.set_index("fp_id").geometry
ratio = ma.loc[pairs["fp_id_m"]].area.values / fa.loc[pairs["fp_id_f"]].area.values
pairs = pairs[(ratio >= 0.7) & (ratio <= 1.4)]
dx = ma.loc[pairs["fp_id_m"]].centroid.x.values - fa.loc[pairs["fp_id_f"]].centroid.x.values
dy = ma.loc[pairs["fp_id_m"]].centroid.y.values - fa.loc[pairs["fp_id_f"]].centroid.y.values
DX, DY = float(pd.Series(dx).median()), float(pd.Series(dy).median())
log.info("FEMA -> Microsoft offset from %d same-building pairs: median dx %+.2f m, dy %+.2f m "
         "(std %.2f / %.2f m)", len(pairs), DX, DY, pd.Series(dx).std(), pd.Series(dy).std())
assert len(pairs) >= 100, "too few FEMA/Microsoft pairs to estimate the offset"
fema["geometry"] = fema.geometry.translate(DX, DY)
fema["shift_dx_m"], fema["shift_dy_m"] = round(DX, 2), round(DY, 2)

ms = assign_to_lots(ms, "Microsoft")
fema = assign_to_lots(fema, "FEMA (shifted)")
n = len(fema)
fema = fema[~fema["lot_id"].isin(ms.loc[ms.area >= MIN_MAIN_M2, "lot_id"])]
log_rows(log, "FEMA: only on lots with no Microsoft footprint >= 20 m2", n, len(fema))

# ---- combine, main building --------------------------------------------------
fp = pd.concat([ms, fema], ignore_index=True)
fp = gpd.GeoDataFrame(fp, geometry="geometry", crs=ms.crs)
fp["area_m2"] = fp.area
eligible = fp[fp["area_m2"] >= MIN_MAIN_M2]
log.info("Footprints below %.0f m2 (not eligible as main building): %d", MIN_MAIN_M2,
         int((fp["area_m2"] < MIN_MAIN_M2).sum()))
main = eligible.sort_values("area_m2", ascending=False).drop_duplicates("lot_id")
fp["is_main"] = fp["fp_id"].isin(main["fp_id"])
log.info("Footprints assigned: %d (Microsoft %d, FEMA %d); main buildings: %d (Microsoft %d, FEMA %d)",
         len(fp), int((fp.source == "Microsoft").sum()), int((fp.source == "FEMA").sum()),
         len(main), int((main.source == "Microsoft").sum()), int((main.source == "FEMA").sum()))

main_cols = main[["lot_id", "fp_id", "source", "area_m2"]].rename(
    columns={"fp_id": "main_fp_id", "source": "main_fp_source", "area_m2": "main_fp_m2"})
n = len(parcels)
out = parcels.merge(main_cols, on="lot_id", how="left")
log_rows(log, "parcels + main building link", n, len(out))
lot_bldg = parcels.groupby("lot_id")["bldg_value"].transform("sum")
out["no_footprint"] = (lot_bldg.values > 0) & out["main_fp_id"].isna()

nf = out[out["no_footprint"]]
log.info("Parcels with building value on lot but no footprint (no_footprint): %d on %d lots, "
         "land+bldg $%s", len(nf), nf["lot_id"].nunique(), f"{nf['value'].sum():,}")
for _, r in nf.drop_duplicates("lot_id").iterrows():
    log.info("  no footprint: %s (built %s, bldg $%s)", r["address"], r["ayb"], f"{r['bldg_value']:,}")
log.info("Parcels with a main building: %d (%d lots); vacant/exempt lots with a footprint: %d",
         int(out["main_fp_id"].notna().sum()), out.loc[out["main_fp_id"].notna(), "lot_id"].nunique(),
         int((out["main_fp_id"].notna() & (out["category"] != "improved")).sum()))

fp.to_parquet(OUT_FP)
out.to_parquet(OUT_PARCELS)
log.info("Wrote %s (%d) and %s (%d)", OUT_FP.name, len(fp), OUT_PARCELS.name, len(out))

# ---- simple layer map -------------------------------------------------------
C_MAIN_M, C_MAIN_F, C_OTHER, C_NOFP = "#2b2b2b", "#7b3294", "#a6a6a6", "#d7301f"
fig, ax = plt.subplots(figsize=(8, 8))
gpd.GeoSeries([study_area], crs=fp.crs).plot(ax=ax, facecolor="none", edgecolor="#1f3b5c",
                                             linewidth=1.2, linestyle="--")
lots.plot(ax=ax, facecolor="#f4f4f4", edgecolor="#cfcfcf", linewidth=0.2)
nf_lots = lots[lots["lot_id"].isin(nf["lot_id"])]
nf_lots.plot(ax=ax, facecolor="none", edgecolor=C_NOFP, linewidth=1.0)
fp[~fp.is_main].plot(ax=ax, color=C_OTHER, linewidth=0)
fp[fp.is_main & (fp.source == "FEMA")].plot(ax=ax, color=C_MAIN_F, linewidth=0)
fp[fp.is_main & (fp.source == "Microsoft")].plot(ax=ax, color=C_MAIN_M, linewidth=0)
handles = [
    Patch(color=C_MAIN_M, label=f"Main building, Microsoft ({int((main.source == 'Microsoft').sum())})"),
    Patch(color=C_MAIN_F, label=f"Main building, FEMA fallback, shifted ({int((main.source == 'FEMA').sum())})"),
    Patch(color=C_OTHER, label=f"Other footprints ({int((~fp.is_main).sum())})"),
    Patch(facecolor="none", edgecolor=C_NOFP, label=f"Built lot with no footprint ({nf['lot_id'].nunique()})"),
    Patch(facecolor="#f4f4f4", edgecolor="#cfcfcf", label="Parcel lot"),
    Line2D([], [], color="#1f3b5c", linestyle="--", label="Hatteras CDP boundary"),
]
ax.legend(handles=handles, loc="upper right", fontsize=8.5)
ax.set_title(f"03 · Building footprints: {len(fp):,} on parcels, {len(main):,} main buildings",
             fontsize=13, loc="left")
ax.set_axis_off()
ax.set_aspect("equal")
fig.text(0.01, 0.01,
         "Sources: Microsoft Global ML Building Footprints (ODbL; tile uploaded 2026-02-23);\n"
         f"FEMA USA Structures (Esri Living Atlas, CC BY 4.0; imagery mostly 2021-09-13; shifted {DX:+.1f} m E, {DY:+.1f} m N "
         "to match Microsoft);\nDare County GIS parcels. CRS: EPSG:6347 (NAD83(2011) / UTM 18N).",
         fontsize=7, color="#444")
fig.tight_layout(rect=(0, 0.055, 1, 1))
fig.savefig(PNG, dpi=200)
log.info("Wrote %s", PNG.relative_to(PNG.parents[1]))
