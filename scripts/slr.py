"""Core exposure logic shared by the pipeline steps and the tests."""
import numpy as np
import pandas as pd

STEP_FT = 0.5
MAX_STEP_FT = 10.0


def to_step(h_ft):
    """Round a water height (ft above MHHW) DOWN to the 0.5-ft step.

    Below 0 ft -> NaN (no mapped water); above 10 ft -> capped at 10 ft (the highest map).
    """
    h = np.asarray(h_ft, dtype=float)
    s = np.floor(np.round(h / STEP_FT, 9)) * STEP_FT   # round(…, 9) guards against 0.49999999 float error
    return np.where(s < 0, np.nan, np.minimum(s, MAX_STEP_FT))


def status(first_wet_ft, chronic_step_ft, episodic_step_ft):
    """Exposure tier of a feature in one year: 'chronic', 'episodic' or 'dry'.

    Tiers do not overlap: chronic wins over episodic. A NaN first-wet height (never reached by
    10 ft) or a NaN step (no mapped water) is 'dry'.
    """
    fw = np.asarray(first_wet_ft, dtype=float)
    ch = np.asarray(chronic_step_ft, dtype=float)
    ep = np.asarray(episodic_step_ft, dtype=float)
    with np.errstate(invalid="ignore"):
        is_ch = ch >= fw
        is_ep = (ep >= fw) & ~is_ch
    return np.where(is_ch, "chronic", np.where(is_ep, "episodic", "dry"))


def first_year(first_wet_ft, years, step_ft):
    """First year whose step reaches each feature's first-wet height (NaN if never).

    `years` and `step_ft` are one scenario's yearly series (non-decreasing steps).
    """
    fw = np.asarray(first_wet_ft, dtype=float)[:, None]
    st = np.asarray(step_ft, dtype=float)[None, :]
    with np.errstate(invalid="ignore"):
        hit = st >= fw
    idx = hit.argmax(axis=1)
    return np.where(hit.any(axis=1), np.asarray(years)[idx], np.nan)


def totals(df: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    """Sum parcel count and land / building / total value by the given columns."""
    return (df.groupby(by, observed=True)
              .agg(parcels=("pin", "size"), land_value=("land_value", "sum"),
                   bldg_value=("bldg_value", "sum"), value=("value", "sum"))
              .reset_index())
