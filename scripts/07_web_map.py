"""Layer 7 — data for the static web map (site/).

Inputs : data/processed/01_study_area.parquet       CDP outline
         data/processed/04_water.parquet            NOAA half-foot connected water, 0-10 ft
         data/processed/04b_water_fine.parquet      exact water every 0.1 ft, 0-10 ft
         data/processed/05_water_heights.parquet    chronic / episodic height per scenario and year
         data/processed/06_parcels_exposure.parquet first year affected per parcel
         data/processed/06_totals.parquet           yearly totals
Outputs: site/data/overlays.pmtiles  layers study_area, parcels   (z11-16)
         site/data/water.pmtiles     layers water_steps, water_fine (z11-16)
         site/data/app.json          scenarios, yearly heights and water levels, yearly totals
         site/data/parcels.json      parcel attribute table for the CSV download (no owner names)
         (site/data/basemap.pmtiles is a Protomaps extract made once by hand; see DATA_SOURCES.md)

Decisions (2026-12-10): tiles built locally and committed in site/ (V); water drawn as stacked
half-foot levels plus the exact 0.1-ft edge (X); default view Intermediate / 2025 / building
rule (Y). Drawn water is clipped to the CDP outline. The drawn 0.1-ft level is the highest one at or below the year's height (rounded
down, as in to_step), so the drawn water never runs ahead of the counts.
"""
import json
import subprocess
import tempfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

from common import PROCESSED, ROOT, get_logger, log_rows
from slr import first_year

SITE_DATA = ROOT / "site" / "data"
SCEN = ["Low", "Intermediate-Low", "Intermediate", "Intermediate-High", "High"]
CODE = {"Low": "L", "Intermediate-Low": "IL", "Intermediate": "I", "Intermediate-High": "IH", "High": "H"}
RULES = {"building": "fw_building_rule", "parcel": "fw_parcel_bound"}
RULE_CODE = {"building": "b", "parcel": "p"}
TIER_CODE = {"chronic": "c", "any": "a"}
CATS = ["improved", "vacant", "exempt", "all"]
MINZOOM, MAXZOOM = 11, 16

log = get_logger("07_web_map")
SITE_DATA.mkdir(parents=True, exist_ok=True)


def fine_level(h):
    """0.1-ft water level drawn for a height: the highest level at or below it (float-safe)."""
    return np.floor(np.asarray(h, dtype=float) * 10 + 1e-6) / 10


def tippecanoe(out: Path, layers: dict[str, Path], extra: list[str]) -> None:
    cmd = ["tippecanoe", "-o", str(out), "--force", "-Z", str(MINZOOM), "-z", str(MAXZOOM),
           "--no-feature-limit", "--no-tile-size-limit", "--no-tiny-polygon-reduction", "--quiet", *extra]
    for name, path in layers.items():
        cmd += ["-L", f"{name}:{path}"]
    subprocess.run(cmd, check=True)
    log.info("Wrote %s (%.1f MB)", out.relative_to(ROOT), out.stat().st_size / 1e6)


# ---- load -------------------------------------------------------------------------------
study = gpd.read_parquet(PROCESSED / "01_study_area.parquet")
water = gpd.read_parquet(PROCESSED / "04_water.parquet")
fine = gpd.read_parquet(PROCESSED / "04b_water_fine.parquet")
heights = pd.read_parquet(PROCESSED / "05_water_heights.parquet")
p = gpd.read_parquet(PROCESSED / "06_parcels_exposure.parquet")
tot = pd.read_parquet(PROCESSED / "06_totals.parquet")
for name, g in [("study area", study), ("water steps", water), ("water fine", fine), ("parcels", p)]:
    log.info("%-12s %5d rows, %s", name, len(g), g.crs.to_string())
heights["scenario"] = heights["scenario"].astype(str)
tot["scenario"] = tot["scenario"].astype(str)
YEARS = sorted(heights["year"].unique().tolist())
assert YEARS == list(range(2025, 2101)), YEARS

# ---- check: first years in the tiles reproduce the published totals --------------------------
n_bad = 0
for sc in SCEN:
    h = heights[heights["scenario"] == sc].sort_values("year")
    for rule, col in RULES.items():
        fy_c = first_year(p[col], h["year"], h["chronic_ft"])
        fy_a = first_year(p[col], h["year"], h["episodic_ft"])
        assert np.array_equal(np.nan_to_num(fy_c), np.nan_to_num(p[f"fy_{rule}_chronic_{sc}"].to_numpy()))
        assert np.array_equal(np.nan_to_num(fy_a), np.nan_to_num(p[f"fy_{rule}_any_{sc}"].to_numpy()))
        for yr in YEARS:
            chronic = fy_c <= yr
            episodic = (fy_a <= yr) & ~chronic
            t = tot[(tot["scenario"] == sc) & (tot["year"] == yr) & (tot["rule"] == rule)
                    & (tot["category"] == "all")].set_index("tier")
            for tier, m in [("chronic", chronic), ("episodic", episodic)]:
                if (int(m.sum()) != int(t.loc[tier, "parcels"])
                        or int(p.loc[m, "value"].sum()) != int(t.loc[tier, "value"])):
                    n_bad += 1
log.info("Check: parcel first years vs 06_totals, %d scenario x rule x year x tier cells differ "
         "(of %d)", n_bad, len(SCEN) * 2 * len(YEARS) * 2)
assert n_bad == 0

# ---- tiles ------------------------------------------------------------------------------
props = pd.DataFrame({
    "id": p["lot_id"].astype(int),
    "pin": p["pin"].astype(str),
    "addr": p["address"].fillna("").astype(str).str.strip(),
    "cat": p["category"].astype(str),
    "cls": p["classdesc"].fillna("").astype(str).str.strip().str.title(),
    "land": p["land_value"].astype(int),
    "bldg": p["bldg_value"].astype(int),
    "val": p["value"].astype(int),
    "basis": p["building_rule_basis"].astype(str),
})
for sc in SCEN:
    for rule in RULES:
        for tier in TIER_CODE:
            props[f"{RULE_CODE[rule]}{TIER_CODE[tier]}_{CODE[sc]}"] = p[f"fy_{rule}_{tier}_{sc}"]

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)

    def geojson(gdf, name):
        out = tmp / f"{name}.geojson"
        g = gdf.to_crs("EPSG:4326")
        n = len(g)
        g = g[g.geometry.notna() & ~g.geometry.is_empty]
        log_rows(log, f"{name}: to EPSG:4326, drop empty", n, len(g))
        g.to_file(out, driver="GeoJSON", COORDINATE_PRECISION=7)
        return out

    pg = gpd.GeoDataFrame(props, geometry=p.geometry.values, crs=p.crs)
    # NaN first years are dropped from the feature properties (never reached by 2100)
    pg_paths = geojson(pg, "parcels")
    gj = json.loads(pg_paths.read_text())
    for f in gj["features"]:
        f["properties"] = {k: (int(v) if isinstance(v, float) and float(v).is_integer() else v)
                           for k, v in f["properties"].items() if v is not None and v == v}
    pg_paths.write_text(json.dumps(gj))
    sa_path = geojson(study[["NAMELSAD", "geometry"]].rename(columns={"NAMELSAD": "name"}), "study_area")
    tippecanoe(SITE_DATA / "overlays.pmtiles", {"parcels": pg_paths, "study_area": sa_path},
               ["--detect-shared-borders"])

    # drawn water is clipped to the CDP outline (decision 2026-12-10); counts are unaffected
    cdp = study.geometry.union_all()
    steps = water[["step_ft", "geometry"]].copy()
    fine_g = fine[["level_ft", "geometry"]].copy()
    for name, g in [("water_steps", steps), ("water_fine", fine_g)]:
        n = len(g)
        g["geometry"] = g.geometry.intersection(cdp).make_valid()
        log_rows(log, f"{name}: clip to CDP outline", n, int((~g.geometry.is_empty).sum()))
    tippecanoe(SITE_DATA / "water.pmtiles",
               {"water_steps": geojson(steps, "water_steps"), "water_fine": geojson(fine_g, "water_fine")},
               ["--simplification=2"])

# ---- app.json: heights, drawn water levels, totals ----------------------------------------
app = {
    "scenarios": [{"key": sc, "code": CODE[sc]} for sc in SCEN],
    "default": {"scenario": "Intermediate", "year": 2025, "rule": "building"},
    "years": YEARS,
    "steps": [float(s) for s in water["step_ft"]],
    "heights": {}, "totals": {},
}
for sc in SCEN:
    h = heights[heights["scenario"] == sc].set_index("year").loc[YEARS]
    app["heights"][sc] = {
        "rise_cm": h["rise_cm_since_2005"].round(1).tolist(),
        "chronic_ft": h["chronic_ft"].round(4).tolist(),
        "episodic_ft": h["episodic_ft"].round(4).tolist(),
        "chronic_level": fine_level(h["chronic_ft"]).round(1).tolist(),
        "episodic_level": fine_level(h["episodic_ft"]).round(1).tolist(),
    }
    app["totals"][sc] = {}
    for rule in RULES:
        app["totals"][sc][rule] = {}
        for tier in ["chronic", "episodic"]:
            app["totals"][sc][rule][tier] = {}
            for cat in CATS:
                t = tot[(tot["scenario"] == sc) & (tot["rule"] == rule) & (tot["tier"] == tier)
                        & (tot["category"] == cat)].set_index("year").loc[YEARS]
                app["totals"][sc][rule][tier][cat] = {
                    k: t[c].astype(int).tolist()
                    for k, c in [("parcels", "parcels"), ("land", "land_value"),
                                 ("bldg", "bldg_value"), ("value", "value")]}
levels_used = sorted({lv for sc in SCEN for k in ["chronic_level", "episodic_level"]
                      for lv in app["heights"][sc][k]})
missing = sorted(set(levels_used) - set(np.round(fine["level_ft"], 1)))
log.info("Drawn 0.1-ft levels: %d distinct (%.1f-%.1f ft); missing from 04b_water_fine: %s",
         len(levels_used), min(levels_used), max(levels_used), missing or "none")
assert not missing
(SITE_DATA / "app.json").write_text(json.dumps(app, separators=(",", ":")))
log.info("Wrote site/data/app.json (%.0f kB)", (SITE_DATA / "app.json").stat().st_size / 1e3)

# ---- parcels.json: attribute table for the CSV download --------------------------------------
cols = list(props.columns)
rows = [[None if (isinstance(v, float) and np.isnan(v)) else (int(v) if isinstance(v, (float, np.floating))
         else v) for v in r] for r in props.itertuples(index=False)]
(SITE_DATA / "parcels.json").write_text(json.dumps({"columns": cols, "rows": rows}, separators=(",", ":")))
log_rows(log, "parcels.json rows", len(p), len(rows))
log.info("Wrote site/data/parcels.json (%.0f kB)", (SITE_DATA / "parcels.json").stat().st_size / 1e3)
