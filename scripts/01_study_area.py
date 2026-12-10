"""Layer 1 — study area: Hatteras CDP (Dare County, NC) from Census TIGER/Line 2024 Places.

Input : data/raw/tiger_2024_place_nc/tl_2024_37_place.zip
Output: data/processed/01_study_area.parquet  (EPSG:6347)
        maps/01_study_area.png
"""
import geopandas as gpd
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

from common import MAPS, PROCESSED, RAW, fix_geometries, get_logger, log_rows, to_analysis_crs

GEOID = "3730100"  # Hatteras CDP
SRC = RAW / "tiger_2024_place_nc" / "tl_2024_37_place.zip"
OUT = PROCESSED / "01_study_area.parquet"
PNG = MAPS / "01_study_area.png"

log = get_logger("01_study_area")

places = gpd.read_file(f"zip://{SRC}")
log.info("Read %s (CRS %s)", SRC.name, places.crs)

sa = places[places["GEOID"] == GEOID]
log_rows(log, "select GEOID 3730100 (Hatteras CDP)", len(places), len(sa))
assert len(sa) == 1, "expected exactly one Hatteras CDP polygon"

sa = fix_geometries(sa, log, "study area")
sa = to_analysis_crs(sa, log, "study area")

sa = sa[["GEOID", "NAMELSAD", "ALAND", "AWATER", "geometry"]].reset_index(drop=True)
area_km2 = sa.area.iloc[0] / 1e6
land_km2 = sa["ALAND"].iloc[0] / 1e6
water_km2 = sa["AWATER"].iloc[0] / 1e6
n_parts = len(sa.geometry.iloc[0].geoms) if sa.geom_type.iloc[0] == "MultiPolygon" else 1
log.info("Geometry type %s, %d part(s), %d hole(s)",
         sa.geom_type.iloc[0], n_parts,
         sum(len(p.interiors) for p in getattr(sa.geometry.iloc[0], "geoms", [sa.geometry.iloc[0]])))
log.info("Area (EPSG:6347): %.3f km2   Census ALAND %.3f km2 + AWATER %.3f km2 = %.3f km2",
         area_km2, land_km2, water_km2, land_km2 + water_km2)
log.info("Bounds (EPSG:6347): %s", [round(v) for v in sa.total_bounds])

PROCESSED.mkdir(parents=True, exist_ok=True)
sa.to_parquet(OUT)
log.info("Wrote %s", OUT.relative_to(OUT.parents[2]))

# ---- simple layer map -------------------------------------------------------
MAPS.mkdir(exist_ok=True)
fig, ax = plt.subplots(figsize=(8, 8))
sa.plot(ax=ax, facecolor="#dfe9f3", edgecolor="#1f3b5c", linewidth=1.5)
ax.set_title("01 · Study area: Hatteras CDP, Dare County, NC", fontsize=14, loc="left")
ax.legend(handles=[Patch(facecolor="#dfe9f3", edgecolor="#1f3b5c",
                         label=f"Hatteras CDP boundary ({area_km2:.2f} km², incl. {water_km2:.2f} km² water)")],
          loc="upper right", frameon=True)
ax.set_axis_off()
ax.set_aspect("equal")
fig.text(0.01, 0.01,
         "Source: U.S. Census Bureau, 2024 TIGER/Line Shapefiles, Places (North Carolina), GEOID 3730100. "
         "CRS: EPSG:6347 (NAD83(2011) / UTM 18N).",
         fontsize=7.5, color="#444")
fig.tight_layout(rect=(0, 0.03, 1, 1))
fig.savefig(PNG, dpi=200)
log.info("Wrote %s", PNG.relative_to(PNG.parents[1]))
