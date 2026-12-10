"""Shared paths, CRS and logging for the Hatteras SLR pipeline."""
import logging
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
PROCESSED = ROOT / "data" / "processed"
MAPS = ROOT / "maps"
LOGS = ROOT / "logs"

ANALYSIS_CRS = "EPSG:6347"  # NAD83(2011) / UTM zone 18N


def get_logger(step: str) -> logging.Logger:
    """Log to the console and to logs/<step>.log (overwritten each run)."""
    LOGS.mkdir(exist_ok=True)
    log = logging.getLogger(step)
    log.setLevel(logging.INFO)
    log.handlers.clear()
    fmt = logging.Formatter("%(asctime)s  %(message)s", "%Y-%m-%d %H:%M:%S")
    for h in (logging.StreamHandler(), logging.FileHandler(LOGS / f"{step}.log", mode="w")):
        h.setFormatter(fmt)
        log.addHandler(h)
    return log


def log_rows(log: logging.Logger, label: str, n_in: int, n_out: int) -> None:
    """Record rows in/out for one processing step."""
    log.info("%-40s rows in %6d  -> out %6d", label, n_in, n_out)


def to_analysis_crs(gdf, log: logging.Logger, label: str):
    """Reproject to EPSG:6347, refusing to run if PROJ would fall back to an inexact transform."""
    from pyproj.transformer import TransformerGroup

    tg = TransformerGroup(gdf.crs, ANALYSIS_CRS, always_xy=True)
    if not tg.best_available:
        raise RuntimeError(
            f"{label}: best transform {gdf.crs.to_string()} -> {ANALYSIS_CRS} needs a missing grid; "
            "run scripts/00_setup_proj_grids.sh"
        )
    log.info("%s: transform %s", label, tg.transformers[0].description)
    n = len(gdf)
    out = gdf.to_crs(ANALYSIS_CRS)
    log_rows(log, f"{label}: reproject {gdf.crs.to_string()} -> {ANALYSIS_CRS}", n, len(out))
    return out


def fix_geometries(gdf, log: logging.Logger, label: str):
    """Repair invalid geometries with make_valid and log how many were fixed."""
    bad = ~gdf.geometry.is_valid
    log.info("%s: %d invalid geometries before make_valid", label, int(bad.sum()))
    if bad.any():
        gdf = gdf.copy()
        gdf.loc[bad, "geometry"] = gdf.loc[bad, "geometry"].make_valid()
        log.info("%s: %d invalid geometries after make_valid", label, int((~gdf.geometry.is_valid).sum()))
    return gdf
