#!/usr/bin/env bash
# Download the NOAA NADCON5 grids PROJ needs for an exact NAD83(1986) -> NAD83(2011)
# conversion (~95 MB) into the active conda env. Run once after creating the env:
#   conda activate hatteras-slr && bash scripts/00_setup_proj_grids.sh
set -euo pipefail
: "${CONDA_PREFIX:?activate the hatteras-slr env first}"
for f in \
  us_noaa_nadcon5_nad83_1986_nad83_harn_conus.tif \
  us_noaa_nadcon5_nad83_harn_nad83_fbn_conus.tif \
  us_noaa_nadcon5_nad83_fbn_nad83_2007_conus.tif \
  us_noaa_nadcon5_nad83_2007_nad83_2011_conus.tif; do
  projsync --target-dir "$CONDA_PREFIX/share/proj" --file "$f" -q
done
echo "NADCON5 grids installed in $CONDA_PREFIX/share/proj"
