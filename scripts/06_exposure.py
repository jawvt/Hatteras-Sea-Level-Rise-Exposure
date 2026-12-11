"""Layer 6 — exposure: first-wet heights, first year affected, yearly totals.

Inputs : data/processed/03_parcels.parquet, 03_footprints.parquet, 04_water.parquet,
         04b_first_wet_ft.tif, 04b_water_fine.parquet, 05_water_heights.parquet
Outputs: data/processed/06_parcels_exposure.parquet  parcels + first-wet heights + first year affected
         data/processed/06_totals.parquet / .csv      totals by scenario x year x rule x tier x category
         data/processed/06_totals_sensitivity.parquet same, "0 ft = today" sensitivity
         maps/06_exposure.png

Decisions (approved 2026-12-10):
  * "Touches" = at least 1 m2 of overlap with a water step polygon.
  * Building rule: a lot's main building is tested against ALL water (incl. water already present at
    0 ft). Lots with no main building (built lots without a footprint, and lots with no building such
    as vacant land) are judged by their land, with the parcel test.
  * Parcel test ("any water on parcel"): only NEW water, i.e. each step minus the 0-ft water
    (canals, harbour, sound, marsh at today's high tide do not count).
  * Parcel upper bound = the earlier of the parcel test and the building rule, so it is never
    below the building rule.
  * Exact heights (approved 2026-12-10): a feature's first-wet height is the lowest exact pixel
    height (04b) among pixels it overlaps by >= 1 m2; yearly water heights are used unrounded.
    The half-foot (polygon) first-wet heights are kept as fw_*_step columns for comparison.
  * Tiers do not overlap: chronic if the chronic height >= first-wet height, else episodic if the
    episodic height reaches it.
  * Check map: Intermediate scenario, 2100, building rule.
"""
import geopandas as gpd
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import rasterio
import shapely
from matplotlib.patches import Patch
from rasterio.features import rasterize

from common import MAPS, PROCESSED, get_logger, log_rows
from slr import first_year, status, totals

MIN_OVERLAP_M2 = 1.0
MAP_SCENARIO, MAP_YEAR = "Intermediate", 2100
RULES = {"building": "fw_building_rule", "parcel": "fw_parcel_bound"}

log = get_logger("06_exposure")
parcels = gpd.read_parquet(PROCESSED / "03_parcels.parquet")
fps = gpd.read_parquet(PROCESSED / "03_footprints.parquet")
water = gpd.read_parquet(PROCESSED / "04_water.parquet").sort_values("step_ft").reset_index(drop=True)
heights = pd.read_parquet(PROCESSED / "05_water_heights.parquet")
log.info("Read %d parcels, %d footprints (%d main), %d water steps, %d scenario-years",
         len(parcels), len(fps), int(fps.is_main.sum()), len(water), len(heights))


def first_wet(geoms: gpd.GeoSeries, step_geoms: list, steps: list) -> np.ndarray:
    """Lowest step whose water overlaps each geometry by >= MIN_OVERLAP_M2 (NaN if none)."""
    fw = np.full(len(geoms), np.nan)
    g = geoms.values
    for step, wg in zip(steps, step_geoms):
        if wg is None or wg.is_empty:
            continue
        todo = np.isnan(fw)
        if not todo.any():
            break
        shapely.prepare(wg)
        cand = todo & shapely.intersects(wg, g)
        if cand.any():
            ov = shapely.area(shapely.intersection(wg, g[cand]))
            idx = np.flatnonzero(cand)[ov >= MIN_OVERLAP_M2]
            fw[idx] = step
    return fw


steps = water["step_ft"].tolist()
all_water = water.geometry.tolist()
w0 = all_water[0]
new_water = [None] + [g.difference(w0) for g in all_water[1:]]

main = fps[fps["is_main"]].reset_index(drop=True)
main["fw_main_bldg"] = first_wet(main.geometry, all_water, steps)
log.info("Main buildings first-wet (all water): %s",
         main["fw_main_bldg"].value_counts(dropna=False).sort_index().to_dict())

parcels["fw_parcel_new"] = first_wet(parcels.geometry, new_water, steps)
log.info("Parcels first-wet (new water only): %s",
         parcels["fw_parcel_new"].value_counts(dropna=False).sort_index().to_dict())



# ---- exact first-wet heights from the 04b pixel raster -------------------------------------
with rasterio.open(PROCESSED / "04b_first_wet_ft.tif") as src:
    FW = src.read(1)
    R_TR, R_CRS = src.transform, src.crs
LAT0 = 35.22
M2_PER_DEG2 = (111320 * np.cos(np.radians(LAT0))) * 110950   # local scale; only used for the 1 m2 test


def exact_first_wet(geoms: gpd.GeoSeries, new_water_only: bool) -> np.ndarray:
    """Lowest exact pixel height among pixels overlapping each geometry by >= MIN_OVERLAP_M2."""
    g4 = geoms.to_crs(R_CRS)
    out = np.full(len(g4), np.nan)
    for i, geom in enumerate(g4.values):
        minx, miny, maxx, maxy = geom.bounds
        ca, ra = ~R_TR * (minx, maxy)
        cb, rb = ~R_TR * (maxx, miny)
        r0, c0 = max(int(np.floor(ra)) - 1, 0), max(int(np.floor(ca)) - 1, 0)
        r1, c1 = min(int(np.ceil(rb)) + 1, FW.shape[0]), min(int(np.ceil(cb)) + 1, FW.shape[1])
        if r1 <= r0 or c1 <= c0:
            continue
        sub_tr = R_TR * rasterio.Affine.translation(c0, r0)
        hit = rasterize([(geom, 1)], out_shape=(r1 - r0, c1 - c0), transform=sub_tr, all_touched=True).astype(bool)
        vals = FW[r0:r1, c0:c1]
        cand = hit & np.isfinite(vals) & ((vals > 0) if new_water_only else True)
        if not cand.any():
            continue
        rr, cc = np.nonzero(cand)
        x0, y0 = sub_tr * (cc, rr)
        boxes = shapely.box(x0, y0 + R_TR.e, x0 + R_TR.a, y0)
        ov = shapely.area(shapely.intersection(boxes, geom)) * M2_PER_DEG2
        ok = ov >= MIN_OVERLAP_M2
        if ok.any():
            out[i] = vals[rr[ok], cc[ok]].min()
    return out


main["fw_main_bldg_exact"] = exact_first_wet(main.geometry, new_water_only=False)
parcels["fw_parcel_new_exact"] = exact_first_wet(parcels.geometry, new_water_only=True)
for lab, ex, st in [("main buildings", main["fw_main_bldg_exact"], main["fw_main_bldg"]),
                    ("parcels (new water)", parcels["fw_parcel_new_exact"], parcels["fw_parcel_new"])]:
    both = ex.notna() & st.notna()
    within = both & (ex <= st + 1e-6) & ((ex > st - 0.5) | (st == 0))
    log.info("%s: exact height within the half-foot interval of the polygon result: %d of %d "
             "(exact-only %d, step-only %d)", lab, int(within.sum()), int(both.sum()),
             int((ex.notna() & st.isna()).sum()), int((ex.isna() & st.notna()).sum()))

n = len(parcels)
p = parcels.merge(main[["fp_id", "fw_main_bldg", "fw_main_bldg_exact"]], left_on="main_fp_id",
                 right_on="fp_id", how="left")
p = p.drop(columns="fp_id")
log_rows(log, "parcels + main building first-wet", n, len(p))

has_main = p["main_fp_id"].notna()
p["building_rule_basis"] = np.where(has_main, "main building",
                                    np.where(p["no_footprint"], "land (no footprint)", "land (no building)"))
p["fw_building_rule_step"] = np.where(has_main, p["fw_main_bldg"], p["fw_parcel_new"])
p["fw_parcel_bound_step"] = np.fmin(p["fw_parcel_new"], p["fw_building_rule_step"])
p["fw_building_rule"] = np.where(has_main, p["fw_main_bldg_exact"], p["fw_parcel_new_exact"])
p["fw_parcel_bound"] = np.fmin(p["fw_parcel_new_exact"], p["fw_building_rule"])
log.info("Exact first-wet (building rule): %d parcels reached by 10 ft, %d never",
         int(p["fw_building_rule"].notna().sum()), int(p["fw_building_rule"].isna().sum()))
log.info("Building-rule basis: %s", p["building_rule_basis"].value_counts().to_dict())
assert (np.nan_to_num(p["fw_parcel_bound"], nan=99) <= np.nan_to_num(p["fw_building_rule"], nan=99)).all()

# ---- first year affected per scenario / tier / rule --------------------------------
SCEN = list(heights["scenario"].cat.categories)
for sc in SCEN:
    h = heights[heights["scenario"] == sc].sort_values("year")
    for rule, col in RULES.items():
        p[f"fy_{rule}_chronic_{sc}"] = first_year(p[col], h["year"], h["chronic_ft"])
        p[f"fy_{rule}_any_{sc}"] = first_year(p[col], h["year"], h["episodic_ft"])

# ---- yearly status and totals --------------------------------------------------------
def yearly_totals(step_cols: tuple[str, str]) -> pd.DataFrame:
    ch_col, ep_col = step_cols
    base = p[["pin", "category", "land_value", "bldg_value", "value", *RULES.values()]]
    out = []
    for _, hr in heights.iterrows():
        for rule, col in RULES.items():
            st = status(base[col], hr[ch_col], hr[ep_col])
            d = base.assign(tier=st)
            d = d[d["tier"] != "dry"]
            t = totals(d, ["tier", "category"])
            t_all = totals(d.assign(category="all"), ["tier", "category"])
            out.append(pd.concat([t, t_all]).assign(scenario=hr["scenario"], year=hr["year"], rule=rule))
    t = pd.concat(out, ignore_index=True)
    # complete the grid so missing combinations are explicit zeros
    grid = pd.MultiIndex.from_product([SCEN, range(2025, 2101), list(RULES), ["chronic", "episodic"],
                                       ["improved", "vacant", "exempt", "all"]],
                                      names=["scenario", "year", "rule", "tier", "category"]).to_frame(index=False)
    t["scenario"] = t["scenario"].astype(str)
    t = grid.merge(t, how="left", on=["scenario", "year", "rule", "tier", "category"]).fillna(0)
    for c in ["parcels", "land_value", "bldg_value", "value"]:
        t[c] = t[c].astype("int64")
    t["scenario"] = pd.Categorical(t["scenario"], categories=SCEN, ordered=True)
    return t


tot = yearly_totals(("chronic_ft", "episodic_ft"))
sens = yearly_totals(("sens_chronic_ft", "sens_episodic_ft"))
log.info("Totals table: %d rows; sensitivity table: %d rows", len(tot), len(sens))

# ---- checks ---------------------------------------------------------------------------
def affected(t):
    a = t[t["category"] == "all"].groupby(["scenario", "year", "rule"], observed=True)[["parcels", "value"]].sum()
    c = t[(t["category"] == "all") & (t["tier"] == "chronic")].set_index(["scenario", "year", "rule"])[["parcels", "value"]]
    return a, c


for name, t in [("main", tot), ("sensitivity", sens)]:
    a, c = affected(t)
    for lab, df in [("chronic + episodic", a), ("chronic", c)]:
        for col in ["parcels", "value"]:
            w = df[col].unstack("year")
            assert (w.diff(axis=1).iloc[:, 1:] >= 0).all().all(), f"{name}: {lab} {col} decreases over time"
            for rule in RULES:
                ws = df[col].xs(rule, level="rule").unstack("scenario")[SCEN]
                assert (ws.diff(axis=1).iloc[:, 1:] >= 0).all().all(), f"{name}: {lab} {col} scenarios out of order"
    bw = a["value"].xs("building", level="rule")
    pw = a["value"].xs("parcel", level="rule")
    assert (pw >= bw).all(), f"{name}: parcel bound below building rule"
log.info("Checks passed: totals never decrease over time; High >= ... >= Low; parcel bound >= building rule")

a, c = affected(tot)
show = pd.DataFrame({
    "bldg rule $M (chronic+episodic)": a["value"].xs("building", level="rule") / 1e6,
    "bldg rule $M chronic": c["value"].xs("building", level="rule") / 1e6,
    "parcel bound $M": a["value"].xs("parcel", level="rule") / 1e6,
    "bldg rule parcels": a["parcels"].xs("building", level="rule"),
}).reset_index()
show = show[show["year"].isin([2025, 2050, 2075, 2100])].round(1)
log.info("Headline totals (all categories):\n%s", show.to_string(index=False))

cmp_rows = []
for _, hr in heights[heights["scenario"] == "Intermediate"].iterrows():
    ex = status(p["fw_building_rule"], hr["chronic_ft"], hr["episodic_ft"]) != "dry"
    stp = status(p["fw_building_rule_step"], hr["chronic_step_ft"], hr["episodic_step_ft"]) != "dry"
    cmp_rows.append({"year": hr["year"], "exact $M": p.loc[ex, "value"].sum() / 1e6,
                     "half-foot $M": p.loc[stp, "value"].sum() / 1e6})
cmp_df = pd.DataFrame(cmp_rows)
log.info("Intermediate, building rule, chronic+episodic: exact vs half-foot ($M), every 5 years:\n%s",
         cmp_df[cmp_df["year"] % 5 == 0].round(1).to_string(index=False))
log.info("Years in which the Intermediate total changes: exact %d, half-foot %d (of 75)",
         int((cmp_df["exact $M"].diff() > 0).sum()), int((cmp_df["half-foot $M"].diff() > 0).sum()))

# ---- save -----------------------------------------------------------------------------
keep = [c for c in p.columns if c not in ("fw_main_bldg", "fw_main_bldg_exact")]
p[keep].to_parquet(PROCESSED / "06_parcels_exposure.parquet")
tot.to_parquet(PROCESSED / "06_totals.parquet")
tot.assign(scenario=tot["scenario"].astype(str)).to_csv(PROCESSED / "06_totals.csv", index=False)
sens.to_parquet(PROCESSED / "06_totals_sensitivity.parquet")
log.info("Wrote 06_parcels_exposure.parquet (%d), 06_totals.parquet/.csv (%d), 06_totals_sensitivity.parquet (%d)",
         len(p), len(tot), len(sens))

# ---- check map: Intermediate 2100, building rule ----------------------------------------
hr = heights[(heights["scenario"] == MAP_SCENARIO) & (heights["year"] == MAP_YEAR)].iloc[0]
p["map_tier"] = status(p["fw_building_rule"], hr["chronic_ft"], hr["episodic_ft"])
sa = gpd.read_parquet(PROCESSED / "01_study_area.parquet")
fine = gpd.read_parquet(PROCESSED / "04b_water_fine.parquet")
lv = lambda h: round(np.floor(round(h * 10, 6)) / 10, 1)      # finest drawn level not above h
wch = fine.loc[fine["level_ft"] == lv(hr["chronic_ft"]), "geometry"].iloc[0]
wep = fine.loc[fine["level_ft"] == lv(hr["episodic_ft"]), "geometry"].iloc[0]
C = {"chronic": "#d7191c", "episodic": "#fdd835", "dry": "#e6e6e6"}
fig, ax = plt.subplots(figsize=(8, 8))
gpd.GeoSeries([wep.intersection(sa.geometry.iloc[0])], crs=p.crs).plot(ax=ax, color="#9ecae1", alpha=0.6, linewidth=0)
gpd.GeoSeries([wch.intersection(sa.geometry.iloc[0])], crs=p.crs).plot(ax=ax, color="#2171b5", alpha=0.6, linewidth=0)
for tier in ["dry", "episodic", "chronic"]:
    d = p[p["map_tier"] == tier]
    if len(d):
        d.plot(ax=ax, facecolor=C[tier], edgecolor="#555", linewidth=0.15, alpha=0.9)
sa.plot(ax=ax, facecolor="none", edgecolor="#1f3b5c", linewidth=1.2, linestyle="--")
row = tot[(tot["scenario"] == MAP_SCENARIO) & (tot["year"] == MAP_YEAR) & (tot["rule"] == "building")
          & (tot["category"] == "all")].set_index("tier")
handles = [
    Patch(facecolor=C["chronic"], edgecolor="#555",
          label=f"Chronic: {row.loc['chronic', 'parcels']:,} parcels, ${row.loc['chronic', 'value'] / 1e6:,.1f}M"),
    Patch(facecolor=C["episodic"], edgecolor="#555",
          label=f"Episodic only: {row.loc['episodic', 'parcels']:,} parcels, ${row.loc['episodic', 'value'] / 1e6:,.1f}M"),
    Patch(facecolor=C["dry"], edgecolor="#555", label="Not reached"),
    Patch(color="#2171b5", alpha=0.6, label=f"Water at {hr['chronic_ft']:.2f} ft (chronic)"),
    Patch(color="#9ecae1", alpha=0.6, label=f"Water at {hr['episodic_ft']:.2f} ft (episodic)"),
]
ax.legend(handles=handles, loc="upper right", fontsize=8, title="Building rule, land + building value",
          title_fontsize=8)
ax.set_title(f"06 · Exposure: {MAP_SCENARIO} scenario, {MAP_YEAR}", fontsize=13, loc="left")
ax.set_axis_off()
ax.set_aspect("equal")
fig.text(0.01, 0.01,
         "Water touches the main building (≥1 m² overlap); lots without one judged by new water on the land. "
         "Exact heights (no 0.5-ft rounding).\nSources: NOAA SLR Viewer NC_Middle2; 2022 Interagency scenarios (8654400); "
         "Dare County parcels and tax roll; Microsoft/FEMA footprints. CRS: EPSG:6347.",
         fontsize=7, color="#444")
fig.tight_layout(rect=(0, 0.04, 1, 1))
fig.savefig(MAPS / "06_exposure.png", dpi=200)
log.info("Wrote maps/06_exposure.png")
