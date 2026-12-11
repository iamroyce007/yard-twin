# Real 3D car meshes with TripoSR (image-to-3D, CPU)

1. `git clone --depth 1 https://github.com/VAST-AI-Research/TripoSR tools/triposr/src`
   Then apply the two local patches: `tsr/models/isosurface.py` falls back to PyMCubes, and `tsr/utils.py` makes `rembg` and `imageio` optional.
2. `pip install transformers==4.35.0 omegaconf==2.3.0 einops==0.7.0 huggingface_hub PyMCubes fast_simplification`
3. Weights (1.68 GB): `curl -L -C - -o tools/triposr/weights/model.ckpt https://huggingface.co/stabilityai/TripoSR/resolve/main/model.ckpt`.
   Also put `config.yaml` from the same repo in `tools/triposr/weights/`.
4. `python tools/triposr/prep.py`: cuts the configurator render (saturated paint, front 3/4 view) out of its white background and floor shadow.
5. `python tools/triposr/generate.py`: about 80 s per car on CPU. Writes `assets/cars/source/<Model>/<Model>_triposr.glb`.
6. `python tools/triposr/postprocess.py`:
   - converts to y-up and puts the front at −z, chosen by matching the traced side profile
   - drops floaters and scales per axis to `data/models.csv`
   - splits into paint, roof and trim parts (`*_parts.glb`) plus a 3,000-triangle fleet LOD (`*_parts_lod.glb`)
7. `python -m tools.car_assets.import_glb`: copies the files to `data/3d/cars/` and writes `manifest.json`, which the viewer loads.

Limits:
- Single-view reconstruction guesses the hidden side and the depth. The raw width came out about 2× too wide, which the per-axis scaling corrects, but the far side and the rear are smoother than the real car.
- The paint is re-tinted per car from a grey shading factor. Glass, tyres, grille and lamps keep the render's own colours.
- The input imagery is © Renault. The meshes are for internal use in this twin only.
