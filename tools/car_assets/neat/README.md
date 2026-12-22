# Car models from the configurator pictures

Makes `data/3d/cars/models/{kwid,kiger,triber,duster}.bin`, read by `web3d/carmodels.js`. See `docs/CAR_MODELS.md` for how accurate they are.

Needs `pip install numpy scipy opencv-python-headless scikit-image shapely jax mapbox_earcut` and node with `npm i meshoptimizer`.
Work in an empty folder (`N` = this folder), one model takes about 1.5 minutes:

    python3 $N/lab.py                                     # masks
    python3 $N/cameras.py                                 # only to redo fit/cams.json
    WARM=1 python3 $N/fit.py Kiger 20                     # only to redo fit/th_Kiger.npy
    for m in Kwid Kiger Triber Duster; do python3 $N/export.py $m; python3 $N/export.py $m lo; done
    cp $N/build.mjs . && npm i meshoptimizer && node build.mjs && cp out/*.bin <repo>/data/3d/cars/models/

`detail.py` holds everything read off the pictures by hand: lamps, grilles, bumpers, plates, seams, rails, badges. Edit it to change a detail.
