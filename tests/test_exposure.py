"""Tests for the height->step lookup, tier logic and the exposure totals.

Run from the repo root:  conda activate hatteras-slr && pytest -q
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from slr import first_year, status, to_step, totals  # noqa: E402

PROCESSED = ROOT / "data" / "processed"
SCEN = ["Low", "Intermediate-Low", "Intermediate", "Intermediate-High", "High"]


# ---- height -> step lookup --------------------------------------------------------
@pytest.mark.parametrize("h, expected", [
    (0.0, 0.0), (0.49, 0.0), (0.5, 0.5), (0.99, 0.5), (1.0, 1.0), (2.36, 2.0), (9.99, 9.5), (10.0, 10.0),
])
def test_to_step_rounds_down(h, expected):
    assert to_step(h) == expected


def test_to_step_float_error_at_boundary():
    # 152.4 cm is exactly 5 ft; float arithmetic can give 4.9999999999
    assert to_step(5.0 - 1e-12) == 5.0
    assert to_step(152.4 / 100 / 0.3048) == 5.0


def test_to_step_below_zero_is_dry_and_above_ten_is_capped():
    assert np.isnan(to_step(-0.01))
    assert to_step(10.7) == 10.0


# ---- tiers --------------------------------------------------------------------------
def test_status_tiers_do_not_overlap():
    fw = np.array([0.0, 1.0, 2.0, 3.0, np.nan])
    st = status(fw, 1.0, 2.5)          # chronic step 1.0, episodic step 2.5
    assert st.tolist() == ["chronic", "chronic", "episodic", "dry", "dry"]


def test_status_nan_step_is_dry():
    assert status([0.0], np.nan, np.nan).tolist() == ["dry"]


def test_first_year():
    years = np.array([2025, 2026, 2027, 2028])
    steps = np.array([0.5, 0.5, 1.0, 1.5])
    fy = first_year([0.0, 1.0, 1.5, 2.0, np.nan], years, steps)
    assert fy[:3].tolist() == [2025, 2027, 2028]
    assert np.isnan(fy[3]) and np.isnan(fy[4])


def test_totals_sum():
    df = pd.DataFrame({"pin": ["a", "b", "c"], "cat": ["x", "x", "y"], "land_value": [1, 2, 3],
                       "bldg_value": [10, 20, 30], "value": [11, 22, 33]})
    t = totals(df, ["cat"]).set_index("cat")
    assert t.loc["x", "parcels"] == 2 and t.loc["x", "value"] == 33 and t.loc["y", "bldg_value"] == 30


# ---- totals from the pipeline (skipped until 06_exposure.py has run) ----------------------
@pytest.fixture(scope="module")
def tot():
    f = PROCESSED / "06_totals.parquet"
    if not f.exists():
        pytest.skip("run scripts/06_exposure.py first")
    return pd.read_parquet(f)


@pytest.fixture(scope="module")
def parcels():
    return pd.read_parquet(PROCESSED / "06_parcels_exposure.parquet")


def _affected(tot, tier=None):
    t = tot[tot["category"] == "all"]
    if tier:
        t = t[t["tier"] == tier]
    return t.groupby(["rule", "scenario", "year"], observed=True)["value"].sum()


@pytest.mark.parametrize("tier", [None, "chronic"])
def test_totals_never_decrease_over_time(tot, tier):
    a = _affected(tot, tier).unstack("year")
    assert (a.diff(axis=1).iloc[:, 1:] >= 0).all().all()


@pytest.mark.parametrize("tier", [None, "chronic"])
def test_scenarios_stay_in_order(tot, tier):
    a = _affected(tot, tier).unstack("scenario")[SCEN]
    assert (a.diff(axis=1).iloc[:, 1:] >= 0).all().all()


def test_parcel_bound_at_least_building_rule(tot):
    a = _affected(tot)
    assert (a.xs("parcel", level="rule") >= a.xs("building", level="rule")).all()


def test_categories_add_up_to_all(tot):
    cats = tot[tot["category"] != "all"].groupby(["scenario", "year", "rule", "tier"], observed=True)[
        ["parcels", "value"]].sum()
    alls = tot[tot["category"] == "all"].set_index(["scenario", "year", "rule", "tier"])[["parcels", "value"]]
    pd.testing.assert_frame_equal(cats.sort_index(), alls.sort_index(), check_dtype=False)


def test_totals_never_exceed_the_village(tot, parcels):
    a = tot[tot["category"] == "all"].groupby(["scenario", "year", "rule"], observed=True)[["parcels", "value"]].sum()
    assert (a["parcels"] <= len(parcels)).all()
    assert (a["value"] <= parcels["value"].sum()).all()


def test_first_year_matches_totals(tot, parcels):
    """Recount 2060 Intermediate (building rule, any tier) from the per-parcel first years."""
    fy = parcels["fy_building_any_Intermediate"]
    n = int((fy <= 2060).sum())
    t = tot[(tot["scenario"] == "Intermediate") & (tot["year"] == 2060) & (tot["rule"] == "building")
            & (tot["category"] == "all")]["parcels"].sum()
    assert n == t


# ---- web map data (layer 7) ------------------------------------------------------------
def test_site_app_json_matches_totals():
    import json
    app_path = ROOT / "site" / "data" / "app.json"
    if not app_path.exists():
        pytest.skip("site/data/app.json not built")
    app = json.loads(app_path.read_text())
    tot = pd.read_parquet(PROCESSED / "06_totals.parquet")
    tot["scenario"] = tot["scenario"].astype(str)
    for sc in SCEN:
        for rule in ["building", "parcel"]:
            for tier in ["chronic", "episodic"]:
                t = tot[(tot["scenario"] == sc) & (tot["rule"] == rule) & (tot["tier"] == tier)
                        & (tot["category"] == "all")].sort_values("year")
                assert app["totals"][sc][rule][tier]["all"]["value"] == t["value"].astype(int).tolist()
                assert app["totals"][sc][rule][tier]["all"]["parcels"] == t["parcels"].astype(int).tolist()
        # drawn 0.1-ft level never runs ahead of the height, and is within 0.1 ft of it
        h = app["heights"][sc]
        for k in ["chronic", "episodic"]:
            ht, lv = np.array(h[f"{k}_ft"]), np.array(h[f"{k}_level"])
            assert (lv <= ht + 1e-6).all() and (ht - lv < 0.1 + 1e-6).all()
            assert (np.diff(lv) >= 0).all()
