"""Layer 5 — sea-level scenarios and yearly water heights, 2025-2100.

Inputs : data/raw/noaa_2022_slr_scenarios/station_8654400_all_percentiles.json
             (2022 Interagency SLR scenarios at Cape Hatteras Fishing Pier 8654400, Esri Living Atlas copy)
         data/raw/noaa_coops/datums_8654467.json, station_*.json  (NOAA CO-OPS metadata API)
Outputs: data/processed/05_water_heights.parquet   one row per scenario x year
         maps/05_scenarios.png

Decisions (approved 2026-12-10):
  * Projections: Cape Hatteras Fishing Pier 8654400 (5 km from the village; the current Hatteras
    gauge 8654467 is not in the 2022 set). Median (50th percentile), straight lines between decades.
  * Datum: projections are relative to 2005; the SLR Viewer maps are relative to MHHW of the
    1983-2001 epoch (centre 1992). Add NOAA's offsets from the same dataset (1992->2000 and
    2000->2005).
  * Episodic tier: NOAA minor high-tide-flood threshold formula 0.04*GT + 0.50 m above MHHW,
    with GT of the current Hatteras gauge 8654467.
  * Heights are rounded DOWN to the 0.5-ft step. Chronic = projected rise; episodic = rise + threshold.
  * Sensitivity: "0 ft = today" (height measured from the 2025 level instead of the 1992 epoch).
"""
import json

import geopandas as gpd
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from shapely.geometry import Point

from common import MAPS, PROCESSED, RAW, get_logger

SRC = RAW / "noaa_2022_slr_scenarios" / "station_8654400_all_percentiles.json"
COOPS = RAW / "noaa_coops"
SA = PROCESSED / "01_study_area.parquet"
OUT = PROCESSED / "05_water_heights.parquet"
PNG = MAPS / "05_scenarios.png"
FT = 0.3048
STEP = 0.5
MAX_STEP = 10.0
YEARS = np.arange(2025, 2101)
SCENARIOS = ["Low", "Intermediate-Low", "Intermediate", "Intermediate-High", "High"]

log = get_logger("05_scenarios")

# ---- projections ----------------------------------------------------------------
feats = json.load(open(SRC))["features"]
proj = pd.DataFrame([f["attributes"] for f in feats])
log.info("Read %s: %d rows (scenario x percentile)", SRC.name, len(proj))
proj = proj[proj["PercentileName"].str.startswith("Medium")]
log.info("Median (50th percentile) rows: %d; station %s %s", len(proj), proj["NOAA_ID"].iloc[0],
         proj["NOAA_Name"].iloc[0])
assert sorted(proj["ScenarioName"]) == sorted(SCENARIOS)
assert (proj["RSL2005__cm_"] == 0).all(), "projections are expected to be relative to 2005"
off_92_00 = proj["Offset_1992_to_2000__cm_"].unique()
off_00_05 = proj["Offset_2000_to_2005__cm_"].unique()
assert len(off_92_00) == 1 and len(off_00_05) == 1
OFFSET_CM = float(off_92_00[0] + off_00_05[0])
log.info("Datum offset 1992 epoch -> 2005: %.0f cm + %.0f cm = %.0f cm (%.3f ft)",
         off_92_00[0], off_00_05[0], OFFSET_CM, OFFSET_CM / 100 / FT)

yr_cols = sorted((c for c in proj.columns if c.startswith("RSL") and c.endswith("__cm_")),
                 key=lambda c: int(c[3:7]))
dec_years = np.array([int(c[3:7]) for c in yr_cols])
log.info("Decadal years in source: %s", dec_years.tolist())

# ---- high-tide-flood threshold -----------------------------------------------------
dat = json.load(open(COOPS / "datums_8654467.json"))
gt_ft = next(d["value"] for d in dat["datums"] if d["name"] == "GT")
assert dat["units"] == "feet" and dat["epoch"] == "1983-2001"
HTF_FT = (0.04 * gt_ft * FT + 0.50) / FT
log.info("HTF threshold: 0.04 x GT (%.2f ft) + 0.50 m = %.3f ft above MHHW", gt_ft, HTF_FT)


def to_step(h_ft):
    """Round DOWN to the 0.5-ft step; below 0 -> NaN (dry), above 10 ft -> capped at 10 and flagged."""
    s = np.floor(np.asarray(h_ft) / STEP) * STEP
    return np.where(s < 0, np.nan, np.minimum(s, MAX_STEP))


rows = []
for _, r in proj.iterrows():
    rise_cm = np.interp(YEARS, dec_years, r[yr_cols].astype(float).values)
    h = (rise_cm + OFFSET_CM) / 100 / FT              # ft above MHHW (1983-2001 epoch)
    h_today = h - h[0]                                 # sensitivity: 0 ft = 2025
    rows.append(pd.DataFrame({
        "scenario": r["ScenarioName"], "year": YEARS,
        "rise_cm_since_2005": rise_cm.round(2),
        "chronic_ft": h.round(4), "episodic_ft": (h + HTF_FT).round(4),
        "chronic_step_ft": to_step(h), "episodic_step_ft": to_step(h + HTF_FT),
        "sens_chronic_step_ft": to_step(h_today), "sens_episodic_step_ft": to_step(h_today + HTF_FT),
        "above_10ft": (h + HTF_FT) > MAX_STEP,
    }))
out = pd.concat(rows, ignore_index=True)
out["scenario"] = pd.Categorical(out["scenario"], categories=SCENARIOS, ordered=True)
out = out.sort_values(["scenario", "year"]).reset_index(drop=True)

# ---- checks ---------------------------------------------------------------------
for col in ["chronic_ft", "episodic_ft", "chronic_step_ft", "episodic_step_ft"]:
    w = out.pivot(index="year", columns="scenario", values=col).fillna(-1)
    assert (w.diff().iloc[1:] >= 0).all().all(), f"{col} decreases over time"
    assert (w.diff(axis=1).iloc[:, 1:] >= -1e-9).all().all(), f"{col} scenarios out of order"
log.info("Checks passed: heights never decrease over time; High >= ... >= Low every year")

summary = out[out["year"].isin([2025, 2050, 2075, 2100])].pivot(
    index="year", columns="scenario", values=["chronic_ft", "chronic_step_ft", "episodic_step_ft"])
log.info("Heights above MHHW (ft) and steps:\n%s", summary.round(2).to_string())
log.info("Rows reaching beyond 10 ft (capped): %d", int(out["above_10ft"].sum()))
out.to_parquet(OUT)
log.info("Wrote %s (%d rows)", OUT.relative_to(OUT.parents[2]), len(out))

# ---- simple layer map + chart ------------------------------------------------------
sa = gpd.read_parquet(SA)
gauges = []
for sid in ["8654400", "8654467"]:
    st = json.load(open(COOPS / f"station_{sid}.json"))["stations"][0]
    gauges.append({"id": sid, "name": st["name"], "geometry": Point(st["lng"], st["lat"])})
gauges = gpd.GeoDataFrame(gauges, crs="EPSG:4269").to_crs(sa.crs)

COL = dict(zip(SCENARIOS, ["#9ecae1", "#6baed6", "#08519c", "#fd8d3c", "#d94801"]))
fig, (ax_m, ax_c) = plt.subplots(1, 2, figsize=(12, 6), gridspec_kw={"width_ratios": [1, 1.5]})
sa.plot(ax=ax_m, facecolor="#dfe9f3", edgecolor="#1f3b5c", linewidth=1.2)
for _, g in gauges.iterrows():
    used = g["id"] == "8654400"
    ax_m.plot(g.geometry.x, g.geometry.y, marker="^" if used else "o", ms=10,
              color="#d7301f" if used else "#555", zorder=3)
    ax_m.annotate(f"{g['id']} {g['name']}\n({'projections' if used else 'tidal range for HTF threshold'})",
                  (g.geometry.x, g.geometry.y), xytext=(6, -22) if used else (-10, -34), textcoords="offset points",
                  fontsize=7.5)
b = sa.total_bounds
ax_m.set_xlim(b[0] - 300, max(b[2], gauges.total_bounds[2]) + 2500)
ax_m.set_ylim(b[1] - 500, b[3] + 300)
ax_m.set_axis_off()
ax_m.set_aspect("equal")
ax_m.set_title("Gauges used", fontsize=10, loc="left")

for sc in SCENARIOS:
    d = out[out["scenario"] == sc]
    ax_c.plot(d["year"], d["chronic_ft"], color=COL[sc], lw=2, label=f"{sc} (chronic)")
    ax_c.plot(d["year"], d["episodic_ft"], color=COL[sc], lw=1, ls="--")
ax_c.plot([], [], color="#555", lw=1, ls="--", label=f"dashed = episodic (+{HTF_FT:.2f} ft HTF threshold)")
ax_c.set_yticks(np.arange(0, 11, 1))
ax_c.set_ylim(0, 10.5)
ax_c.grid(axis="y", color="#ddd", lw=0.6)
ax_c.set_xlim(2025, 2100)
ax_c.set_ylabel("Water level, ft above MHHW (1983–2001 epoch)")
ax_c.legend(fontsize=7.5, loc="upper left", frameon=False)
ax_c.set_title("Yearly water height by scenario (median)", fontsize=10, loc="left")
fig.suptitle("05 · Sea-level scenarios: NOAA 2022 Interagency, Cape Hatteras Fishing Pier (8654400)",
             fontsize=13, x=0.01, ha="left")
fig.text(0.01, 0.01,
         "Sources: 2022 Interagency Sea Level Rise Task Force scenarios (Esri Living Atlas copy, CC BY 4.0), median; "
         f"offset 1992→2005 = {OFFSET_CM:.0f} cm from the same dataset;\nNOAA CO-OPS datums for 8654467 "
         f"(GT {gt_ft:.2f} ft). Steps rounded down to 0.5 ft in the analysis. Map CRS: EPSG:6347.",
         fontsize=7, color="#444")
fig.tight_layout(rect=(0, 0.05, 1, 0.95))
fig.savefig(PNG, dpi=200)
log.info("Wrote %s", PNG.relative_to(PNG.parents[1]))
