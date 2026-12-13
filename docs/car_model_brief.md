# Prompt: build 3D models of four Renault India cars for a yard digital twin

Copy everything below the line into the other LLM. Attach the reference images listed in "Reference images". If the LLM can read this repository, it can open them directly.

---

You are a 3D modeller and technical artist. Build accurate, game-ready 3D models of four production cars: the **Renault Kwid, Kiger, Triber and Duster** (current India-market versions). They will be drawn about 6,500 times at once in a browser-based (three.js) digital twin of a car-shipping yard. They will also be viewed up close, one at a time.

## 1. Exact dimensions

Scale each model exactly to these figures, ±10 mm. Do not use dimensions from anywhere else.

| Model | Body | Length | Width (excl. mirrors) | Height | Wheelbase |
|---|---|---|---|---|---|
| Kwid | Hatchback | 3731 mm | 1579 mm | 1474 mm | 2422 mm |
| Kiger | Compact SUV | 3990 mm | 1750 mm | 1605 mm | 2500 mm |
| Triber | 7-seat MPV | 3990 mm | 1739 mm | 1643 mm | 2636 mm |
| Duster | Midsize SUV | 4343 mm | 1813 mm | 1659 mm | 2657 mm |

Ground clearance, track width, tyre size and overhangs are **not given**. Measure them from the reference images, scaling by the known length and wheelbase. Write down every value you measured and how you got it.

## 2. Reference images

Renault's own online-configurator renders are the only shape reference. Each model has three fixed views:
- side, exactly 90°;
- front three-quarter, camera about 132° from the car's nose axis;
- rear three-quarter, about 48°.

All are 1280×960 on a white background. In the repository they are at `data/3d/cars/reference/<Model>/paint_<CODE>_side.jpg`, `_34.jpg` and `_rear34.jpg`. There is one set per paint code.

Use them to get right:
- the roof line;
- the glass line;
- the bonnet and windscreen angles;
- the wheel-arch shape;
- the lamp and grille outlines;
- the body-side creases;
- the cladding;
- the roof rails;
- the mirror and wheel design.

Do not copy or buy third-party model files. Build each model yourself from these references.

## 3. Output format (strict)

The viewer loads each model with three.js GLTFLoader. For each model deliver **two GLB files**:
- `<Model>.glb`: full detail, at most 60,000 triangles. Used for the selected car and the 3D close-up.
- `<Model>_lod.glb`: fleet detail, at most 1,500 triangles. Used for the 6,500 instanced cars, so keep the silhouette and drop the detail.

Coordinate frame:
- metres;
- +Y up;
- the car's **front points to −Z**;
- the origin is at the centre of the car on the ground (tyres touch y = 0).

Each GLB holds exactly **three meshes**, named exactly:
1. `paint`: every body-colour panel. Use **vertex colours**, with no texture. The vertex colours are a neutral light-grey shading only, not a hue, because the viewer multiplies them by any of the paint colours below.
2. `roof`: the roof panel, plus the pillars where the dual-tone versions paint them black. It is the same kind of grey shading; the viewer tints it with the roof colour.
3. `trim`: everything else, with true vertex colours in sRGB. That covers:
   - glass (dark, about #141c26);
   - black plastic cladding;
   - grille;
   - lamps;
   - tyres;
   - wheels;
   - mirrors;
   - badges;
   - number-plate area.

   Wheels are part of `trim`. They don't need to spin.

Also:
- no textures, materials or lights;
- no cameras, animations or extra nodes;
- normals facing outward;
- watertight where possible;
- no duplicate or degenerate triangles.

## 4. Paints the viewer will apply

These are listed so you can check that panel shading reads well on dark and light paints. Do not bake them into the model.

| Model | Paint | Hex | Dual-tone roof hex |
|---|---|---|---|
| Kwid | Ice Cool White, Fiery Red, Moonlight Silver, Zanskar Blue, Outback Bronze | #d1d4d4, #7b302f, #b1b6ba, #21566e, #4c4c42 | #1e1f20 (for White, Red, Silver, Blue) |
| Kiger | Oasis Yellow, Shadow Grey, Caspian Blue, Ice Cool White, Moonlight Silver, Stealth Black, Radiant Red | #e7c03b, #616161, #2f7fc6, #ececec, #b6b6b6, #2e312f, #b72f32 | #2e312f (for Yellow, Grey, White, Red) |
| Triber | Amber Terracotta, Shadow Grey, Zanskar Blue, Ice Cool White, Moonlight Silver, Stealth Black | #9b553f, #6e6e6e, #3f95b0, #d0d0d0, #b7b6b4, #3e3e3e | #16181b (for White, Grey, Terracotta) |
| Duster | Pearl White, Moonlight Silver, Stealth Black, River Blue, Sunset Red, Mountain Jade Green | #ecece8, #b6b6b5, #050505, #1e3459, #a80a0e, #2b421c | #050505 (for White, Blue, Red, Green) |

## 5. Acceptance test

Each model is scored against the three configurator renders of its reference paint. The model is rendered unlit, with the camera fitted to each render, and compared on two measures:
- **outline IoU**: overlap of the rendered silhouette and the car's silhouette in the photo;
- **colour**: 1 − mean |RGB difference| / 255 over the overlap.

Match = IoU × colour, averaged over the three views. The current models score:
- outline IoU: 96.5–97.1 % (side), 92.7–95.5 % (front ¾), 94.2–95.2 % (rear ¾);
- match: 85.4–86.6 %.

**Your models must beat these, with outline IoU ≥ 97 % in every view.** If you can run Python, the scorer is `tools/car_assets/match_score.py` in the repository. Otherwise, overlay your renders on the three views yourself and report the IoU you measured.

Known weak spots of the current models, to avoid:
- a bump at the base of the windscreen;
- a smeared bonnet and tailgate;
- a body that is too rounded in cross-section; real sides are flatter, with sharp shoulder creases;
- wheel arches that don't follow the cladding.

## 6. What to hand back

1. The 8 GLB files (4 models × full + lod).
2. A `manifest.json` in this shape:

   ```json
   {
     "<Model>": {
       "file": "cars/<Model>.glb",
       "file_lod": "cars/<Model>_lod.glb",
       "source_file": "<your tool and source file>",
       "license": "original work for this project"
     }
   }
   ```

3. A short report per model:
   - triangle counts;
   - measured length, width, height and wheelbase against the table, with the error in mm;
   - the IoU per view, with how you measured it and its uncertainty;
   - every dimension you had to estimate, with its source and error bar.

Never state a number without its error estimate. If something can't be measured from the references, say "not confirmed"; do not guess.
