#!/usr/bin/env bash
# The inputs and trained models are too large for git. Check that they are in ./data.
cd "$(dirname "$0")/.." || exit 1
missing=0
for f in raw/aoi1_composite_2022.tif raw/usa_cdl_aoi1.tif raw/Pl_usa_aoi1_wgs84.shp \
         models/cropland_lstm/model.pt models/cropland_lstm.metrics.json \
         models/croptype_inceptiontime/model_export.pt models/croptype_inceptiontime/classes.json \
         models/croptype_inceptiontime.metrics.json; do
  if [ -e "data/$f" ]; then echo "ok       data/$f"; else echo "MISSING  data/$f"; missing=1; fi
done
[ $missing = 0 ] && echo "All inputs are in place. Next: make up, then make seed." || { echo "Copy the missing files from a teammate."; exit 1; }
