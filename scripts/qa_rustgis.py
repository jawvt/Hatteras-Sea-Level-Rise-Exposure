"""QA — RustGIS screenshots and a hand check of 3 parcels.

Hand check (logged to logs/qa_rustgis.log): for one red, one yellow and one dry-in-2050 parcel
(Intermediate, building rule), recompute independently of 06_exposure.py
  * land and building value from the raw county tax roll,
  * the main building's first-wet height from the 0.1-ft water polygons (>= 1 m2 overlap) and
    from the 04b raster under the footprint,
  * the first year affected from 05_water_heights.
Screenshots (maps/qa/*.png, rendered headless with rustgis-cli over NC OneMap 2020
orthoimagery): layer alignment, water at three heights, the first-wet raster, the 3 parcels.

Usage: python scripts/qa_rustgis.py [check] [align] [water] [raster] [parcels]   (default: all)
Needs rustgis-cli on PATH and network access for the imagery tiles.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from rasterio.mask import mask

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import LOGS, PROCESSED, RAW, ROOT, get_logger  # noqa: E402

P = PROCESSED
OUT = ROOT / "maps" / "qa"
TMP = Path(tempfile.mkdtemp(prefix="qa_rustgis_"))
IMAGERY = "https://services.nconemap.gov/secure/rest/services/Imagery/Orthoimagery_Latest_cached/ImageServer/tile/{z}/{y}/{x}"
OUT.mkdir(parents=True, exist_ok=True)
CHECK_PINS = {"red (chronic by 2050)": "958408990631", "yellow (episodic by 2050)": "958520922192",
              "dry in 2050": "959405098006"}
log = get_logger("qa_rustgis")

def add(path, name, where=None):
    c = [f"layer.addData={json.dumps({'path': str(path), 'name': name})}"]
    if where:
        c.append(f"layer.definitionQuery={json.dumps({'layer': name, 'where': where})}")
    return c


def cmd(cid, **params):
    return [f"{cid}={json.dumps(params)}"]


def water(level, name, color, transp):
    return (add(P / "04b_water_fine.parquet", name, f"level_ft > {level - 0.05:.2f} AND level_ft < {level + 0.05:.2f}")
            + cmd("layer.color", layer=name, color=color) + cmd("layer.outline", layer=name, color=color, width=0.6)
            + cmd("layer.transparency", layer=name, value=transp))


def outline(path, name, color, width, where=None):
    return add(path, name, where) + cmd("layer.noFill", layer=name) + cmd("layer.outline", layer=name, color=color, width=width)


def extent_of(gdf, pad_m):
    """[minx, miny, maxx, maxy] in EPSG:6347 metres."""
    return [float(v) for v in gdf.to_crs(6347).buffer(pad_m).total_bounds]


def ll_extent(lon0, lat0, lon1, lat1):
    g = gpd.GeoSeries.from_xy([lon0, lon1], [lat0, lat1], crs=4326).to_crs(6347)
    return [g.x.min(), g.y.min(), g.x.max(), g.y.max()]


def view(ext, w, h):
    """Centre and map scale so the extent fills a w x h px render (96 dpi)."""
    cx, cy = (ext[0] + ext[2]) / 2, (ext[1] + ext[3]) / 2
    c = gpd.GeoSeries.from_xy([cx], [cy], crs=6347).to_crs(4326).iloc[0]
    px_m = 0.0254 / 96
    scale = max((ext[2] - ext[0]) / (w * px_m), (ext[3] - ext[1]) / (h * px_m))
    return cmd("map.goToXY", lon=round(c.x, 7), lat=round(c.y, 7), scale=round(scale))


def shot(name, cmds, extent, w=1600, h=1100):
    proj = TMP / f"{name}.rgis"
    args = ["rustgis-cli", "run"]
    for c in cmds + view(extent, w, h):
        args += ["--cmd", c]
    args += ["--save", str(proj)]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"{name}: run failed\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    out = OUT / f"{name}.png"
    r = subprocess.run(["rustgis-cli", "render", str(proj), str(out), "--width", str(w), "--height", str(h),
                        "--tiles", IMAGERY], capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"{name}: render failed\n{r.stderr[-2000:]}")
    log.info("wrote %s", out.relative_to(ROOT))


study = gpd.read_parquet(P / "01_study_area.parquet")
parcels = gpd.read_parquet(P / "06_parcels_exposure.parquet")
CDP = extent_of(study, 80)
cdp_line = outline(P / "01_study_area.parquet", "Hatteras CDP", "#ffffff", 2.5)
fp = (add(P / "03_footprints.parquet", "other footprints", "is_main = false")
      + cmd("layer.color", layer="other footprints", color="#00e5ff80")
      + cmd("layer.outline", layer="other footprints", color="#00e5ff", width=1)
      + add(P / "03_footprints.parquet", "main buildings", "is_main = true")
      + cmd("layer.color", layer="main buildings", color="#ff3b3080")
      + cmd("layer.outline", layer="main buildings", color="#ff3b30", width=1.2))
parcel_lines = outline(P / "06_parcels_exposure.parquet", "parcels", "#ffe600", 0.8)


def hand_check():
    raw = pd.read_csv(RAW / "dare_tax_2026-12-09" / "00county.csv", dtype=str,
                      usecols=["PIN", "LAND_VALUE", "BLDG_VALUE", "MISC_VALUE", "TOTAL_VALU"])  # no owner fields
    fp = gpd.read_parquet(P / "03_footprints.parquet")
    fine = gpd.read_parquet(P / "04b_water_fine.parquet").sort_values("level_ft")
    h = pd.read_parquet(P / "05_water_heights.parquet")
    h = h[h["scenario"].astype(str) == "Intermediate"].sort_values("year")
    src = rasterio.open(P / "04b_first_wet_ft.tif")
    ok = True
    for lab, pin in CHECK_PINS.items():
        r = parcels[parcels.pin == pin].iloc[0]
        f = fp[fp.fp_id == r.main_fp_id].iloc[0]
        t = raw[raw.PIN == pin].iloc[0]
        land_ok = int(t.LAND_VALUE) == r.land_value and int(t.BLDG_VALUE) == r.bldg_value
        hit = next((lv for lv, g in zip(fine.level_ft, fine.geometry)
                    if g is not None and g.intersection(f.geometry).area >= 1), None)
        g = gpd.GeoSeries([f.geometry], crs=fp.crs).to_crs(src.crs)
        px, _ = mask(src, list(g.geometry), crop=True, all_touched=False, filled=False)
        fw = r.fw_building_rule
        fe = h.year[h.episodic_ft >= fw].min()
        fc = h.year[h.chronic_ft >= fw].min()
        checks = {
            "values match tax roll": land_ok,
            "0.1-ft polygon level brackets first-wet": hit is not None and hit - 0.1 - 1e-6 < fw <= hit + 1e-6,
            "raster min under footprint = first-wet": abs(float(np.ma.min(px)) - fw) < 1e-3,
            "first year minor flood": fe == r.fy_building_any_Intermediate,
            "first year high tide": (fc == r.fy_building_chronic_Intermediate)
                                    or (np.isnan(fc) and np.isnan(r.fy_building_chronic_Intermediate)),
        }
        ok &= all(checks.values())
        log.info("%s: %s (PIN %s), main building %s %.0f m2", lab, r.address, pin, f.fp_id, f.geometry.area)
        log.info("  tax roll land %s bldg %s misc %s total %s | pipeline land %d bldg %d value (land+bldg) %d",
                 t.LAND_VALUE, t.BLDG_VALUE, t.MISC_VALUE, t.TOTAL_VALU, r.land_value, r.bldg_value, r.value)
        log.info("  first-wet %.3f ft | first 0.1-ft polygon touching %.1f ft | raster min %.3f ft",
                 fw, hit, float(np.ma.min(px)))
        log.info("  Intermediate first year: minor flood %s (pipeline %d), high tide %s (pipeline %d)",
                 fe, r.fy_building_any_Intermediate, fc, r.fy_building_chronic_Intermediate)
        log.info("  %s", "; ".join(f"{k}: {'OK' if v else 'FAIL'}" for k, v in checks.items()))
    log.info("Hand check: %s", "all OK" if ok else "FAILURES")
    return ok


which = sys.argv[1:] or ["check", "align", "water", "raster", "parcels"]
if "check" in which:
    hand_check()

if "align" in which:
    shot("qa_01_alignment_overview", parcel_lines + fp + cdp_line, CDP)
    detail = ll_extent(-75.6905, 35.2140, -75.6835, 35.2182)   # harbour / NC 12 block
    shot("qa_02_alignment_detail", parcel_lines + fp + cdp_line, detail)

if "water" in which:
    for i, (yr, ch, ep) in enumerate([(2025, 0.6, 2.3), (2050, 1.4, 3.1), (2100, 4.1, 5.8)]):
        shot(f"qa_0{3 + i}_water_intermediate_{yr}",
             water(ep, f"minor flood {ep} ft", "#7fd4ff", 45) + water(ch, f"high tide {ch} ft", "#0050ff", 35)
             + outline(P / "06_parcels_exposure.parquet", "parcels", "#ffe600", 0.4) + cdp_line, CDP)

if "raster" in which:
    shot("qa_06_first_wet_raster",
         [f"layer.addData={json.dumps({'path': str(P / '04b_first_wet_ft.tif'), 'name': 'first-wet height (ft)'})}"]
         + cmd("raster.symbology", layer="first-wet height (ft)", type="stretch", ramp="Spectral")
         + cmd("raster.stretch", layer="first-wet height (ft)", type="custom", min=0, max=6)
         + cmd("raster.mask", layer="first-wet height (ft)", min=0.001, max=10)
         + cmd("layer.transparency", layer="first-wet height (ft)", value=15)
         + outline(P / "06_parcels_exposure.parquet", "parcels", "#000000", 0.3) + cdp_line, CDP)

if "parcels" in which:
    checks = [("qa_07_parcel_red_flambeau", "958408990631", 1.1),   # level = first 0.1-ft water touching
              ("qa_08_parcel_yellow_kohler", "958520922192", 2.4),
              ("qa_09_parcel_dry_hatteras_escape", "959405098006", 4.2)]
    for name, pin, lv in checks:
        r = parcels[parcels.pin == pin]
        fid = r.main_fp_id.iloc[0]
        shot(name,
             water(lv, f"water {lv} ft (first touches building)", "#0050ff", 40)
             + outline(P / "06_parcels_exposure.parquet", "parcels", "#ffe600", 0.8)
             + outline(P / "06_parcels_exposure.parquet", "this parcel", "#ff00ff", 3, f"pin = '{pin}'")
             + outline(P / "03_footprints.parquet", "main building", "#ff3b30", 2.5, f"fp_id = '{fid}'"),
             extent_of(r, 70), 1200, 900)
