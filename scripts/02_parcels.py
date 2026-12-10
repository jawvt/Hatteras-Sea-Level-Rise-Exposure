"""Layer 2 — parcels + assessed values for the Hatteras CDP.

Inputs : data/raw/dare_gis_parcels/gis_polygons.zip      (Dare County GIS, DBF date 2026-11-06)
         data/raw/dare_tax_2026-12-09/00county.csv        (Dare County tax roll, file date 2026-12-09)
         data/processed/01_study_area.parquet
Outputs: data/processed/02_parcels.parquet  (EPSG:6347, one row per PIN, no owner fields)
         maps/02_parcels.png

Decisions (approved 2026-12-09):
  * Value = LAND_VALUE + BLDG_VALUE from the tax roll (Jan 1 2025 revaluation). MISC_VALUE is
    kept as a column but excluded from totals.
  * Tax roll: primary-owner row (TXTG_OWN == "P"), or the only row for a PIN; secondary-owner
    rows repeat the value. Where a PIN has two primary rows, the row with values is kept.
  * Shapefile: exact per-owner duplicate polygons collapsed to one per PIN.
  * Datum: the county exported NAD83 State Plane to EPSG:3857 with no datum shift, so its
    coordinates are read as NAD83(1986) and shifted to NAD83(2011) with NADCON5
    (matches NC OneMap's State Plane copy to 0.000 m).
  * Selection: parcel's representative point inside the CDP.
  * Join: shapefile pin14 == tax PIN; polygons missing from the roll are dropped and logged.
  * Category (exclusive, in this order): exempt (TXRE_STATU == "E"), vacant (CLASSDESC contains
    "VACANT LAND"), improved (everything else).
  * Parcels with no values in the roll (records still being created) are kept at $0 with
    value_pending = True.
  * Parcel count = tax parcels (each condo / boat-slip unit counts once), not ground lots.
"""
import geopandas as gpd
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.patches import Patch

from common import MAPS, PROCESSED, RAW, fix_geometries, get_logger, log_rows, to_analysis_crs

SHP = RAW / "dare_gis_parcels" / "gis_polygons.zip"
TAX = RAW / "dare_tax_2026-12-09" / "00county.csv"
SA = PROCESSED / "01_study_area.parquet"
OUT = PROCESSED / "02_parcels.parquet"
PNG = MAPS / "02_parcels.png"

# Only non-personal fields are read; owner names and mailing addresses never enter the pipeline.
SHP_COLS = ["pin14", "parcel", "taxdist"]
TAX_COLS = ["PIN", "Parcel", "District", "ST_", "Dir", "ST_NAME", "TOWN", "SUBDIVISIO", "UNITS",
            "PUSE", "CLASSDESC", "LUSE1", "AYB", "HTFL", "STRY", "LAND_VALUE", "BLDG_VALUE",
            "MISC_VALUE", "TOTAL_VALU", "TXRE_STATU", "TXTG_OWN"]
VALUE_COLS = ["LAND_VALUE", "BLDG_VALUE", "MISC_VALUE", "TOTAL_VALU"]

log = get_logger("02_parcels")
study_area = gpd.read_parquet(SA).geometry.iloc[0]

# ---- parcel polygons ---------------------------------------------------------
p = gpd.read_file(f"/vsizip/{SHP}", columns=SHP_COLS)
log.info("Read %s: %d polygons, CRS %s", SHP.name, len(p), p.crs.to_string())

n = len(p)
p["_wkb"] = p.geometry.to_wkb()
copies = p.groupby("pin14")["_wkb"].nunique()
assert (copies == 1).all(), f"{int((copies > 1).sum())} PINs have differing geometries"
p = p.drop_duplicates("pin14").drop(columns="_wkb")
log_rows(log, "collapse per-owner duplicate polygons", n, len(p))

p = fix_geometries(p, log, "parcels")

# EPSG:3857 coordinates are really NAD83(1986) (exported with a null datum shift).
n = len(p)
p = p.to_crs("EPSG:4326").set_crs("EPSG:4269", allow_override=True)
log_rows(log, "unproject 3857 -> lon/lat, relabel NAD83", n, len(p))
p = to_analysis_crs(p, log, "parcels")

n = len(p)
p = p[p.representative_point().within(study_area)].copy()
log_rows(log, "representative point inside CDP", n, len(p))

# ---- tax roll ----------------------------------------------------------------
t = pd.read_csv(TAX, dtype=str, usecols=TAX_COLS)
log.info("Read %s: %d rows", TAX.name, len(t))
n = len(t)
only_row = ~t["PIN"].duplicated(keep=False)
t = t[(t["TXTG_OWN"] == "P") | only_row].drop(columns="TXTG_OWN")
log_rows(log, "tax roll: primary-owner (or only) row", n, len(t))
# A PIN can still have two primary rows when a record is mid-update; keep the row with values.
dup = t["PIN"].duplicated(keep=False)
for pin, g in t[dup].groupby("PIN"):
    log.info("  PIN %s has %d primary rows (parcels %s, LAND_VALUE %s); keeping the row with values",
             pin, len(g), list(g["Parcel"]), list(g["LAND_VALUE"]))
n = len(t)
t = t[~dup | t["LAND_VALUE"].notna()]
log_rows(log, "tax roll: drop empty duplicate primary rows", n, len(t))
assert t["PIN"].is_unique, "tax PIN still not unique"

# ---- join --------------------------------------------------------------------
n = len(p)
j = p.merge(t, left_on="pin14", right_on="PIN", how="left", indicator=True)
missing = j[j["_merge"] == "left_only"]
for _, r in missing.iterrows():
    log.info("  dropped: polygon PIN %s (parcel %s) not in tax roll", r["pin14"], r["parcel"])
j = j[j["_merge"] == "both"].drop(columns=["_merge", "pin14", "parcel"])
log_rows(log, "join pin14 == tax PIN (inner)", n, len(j))

for c in VALUE_COLS:
    j[c] = pd.to_numeric(j[c], errors="raise")
j["value_pending"] = j[VALUE_COLS].isna().all(axis=1)
partial = j[VALUE_COLS].isna().any(axis=1) & ~j["value_pending"]
assert not partial.any(), f"{int(partial.sum())} parcels have only some values blank"
for _, r in j[j["value_pending"]].iterrows():
    log.info("  value pending ($0): PIN %s, %s, %s", r["PIN"], r["ST_NAME"], r["CLASSDESC"])
log.info("Parcels with no values in roll, kept at $0 (value_pending): %d", int(j["value_pending"].sum()))
j[VALUE_COLS] = j[VALUE_COLS].fillna(0).astype("int64")

# ---- derived fields ----------------------------------------------------------
j["value"] = j["LAND_VALUE"] + j["BLDG_VALUE"]
j["category"] = "improved"
j.loc[j["CLASSDESC"].str.contains("VACANT LAND", case=False, na=False), "category"] = "vacant"
j.loc[j["TXRE_STATU"] == "E", "category"] = "exempt"
j["address"] = (j[["ST_", "Dir", "ST_NAME"]].fillna("").agg(" ".join, axis=1)
                .str.replace(r"\s+", " ", regex=True).str.strip())
j = j.rename(columns=str.lower).rename(columns={"st_": "st_num", "subdivisio": "subdivision"})
j = gpd.GeoDataFrame(j, geometry="geometry", crs=p.crs)

summary = j.groupby("category").agg(parcels=("pin", "size"), land=("land_value", "sum"),
                                     bldg=("bldg_value", "sum"), value=("value", "sum"))
summary.loc["TOTAL"] = summary.sum()
log.info("Summary by category ($):\n%s", summary.to_string())
log.info("MISC_VALUE excluded from totals: $%s", f"{j['misc_value'].sum():,}")
log.info("Geometry types: %s", j.geom_type.value_counts().to_dict())

j.to_parquet(OUT)
log.info("Wrote %s (%d rows)", OUT.relative_to(OUT.parents[2]), len(j))

# ---- simple layer map -------------------------------------------------------
COLORS = {"improved": "#f28e2b", "vacant": "#b5b5b5", "exempt": "#1e5631"}
LABELS = {"improved": "Improved (taxable)", "vacant": "Vacant", "exempt": "Tax-exempt / public"}
fig, ax = plt.subplots(figsize=(8, 8))
gpd.GeoSeries([study_area], crs=j.crs).plot(ax=ax, facecolor="none", edgecolor="#1f3b5c",
                                           linewidth=1.2, linestyle="--")
for cat, color in COLORS.items():
    j[j["category"] == cat].plot(ax=ax, facecolor=color, edgecolor="white", linewidth=0.15)
handles = [Patch(facecolor=COLORS[c], label=f"{LABELS[c]}: {int(summary.loc[c, 'parcels']):,} parcels, "
                 f"${summary.loc[c, 'value'] / 1e6:,.1f}M") for c in COLORS]
handles.append(Patch(facecolor="none", edgecolor="#1f3b5c", linestyle="--", label="Hatteras CDP boundary"))
ax.legend(handles=handles, loc="upper right", fontsize=8.5, title="Land + building assessed value",
          title_fontsize=8.5)
ax.set_title(f"02 · Parcels and assessed values: {len(j):,} parcels, "
             f"${summary.loc['TOTAL', 'value'] / 1e6:,.1f}M", fontsize=13, loc="left")
ax.set_axis_off()
ax.set_aspect("equal")
fig.text(0.01, 0.01,
         "Sources: Dare County GIS parcel polygons (2026-11-06); Dare County tax roll 00county.csv (2026-12-09), "
         "values from Jan 1 2025 revaluation;\nU.S. Census Bureau TIGER/Line 2024. CRS: EPSG:6347 (NAD83(2011) / UTM 18N). "
         "Misc improvements excluded.", fontsize=7, color="#444")
fig.tight_layout(rect=(0, 0.04, 1, 1))
fig.savefig(PNG, dpi=200)
log.info("Wrote %s", PNG.relative_to(PNG.parents[1]))
