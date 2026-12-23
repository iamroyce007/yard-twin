# 3D car models

The Kwid, Kiger, Triber and Duster in the 3D view are original models made for this twin. No third-party model files were used.
The shape was measured on Renault India's configurator pictures (`data/3d/cars/reference/`, internal reference only, do not
redistribute) and scaled to the catalogue length, width and height in `data/models.csv`. No photo is pasted on the car.

## How they are made (`tools/car_assets/neat/`)

1. Comparing the same picture in different paints gives the exact edge of the paintwork, dual-tone roof and trim.
2. The cameras of the side, front 3/4 and rear 3/4 pictures are solved together (1.1 px RMS).
3. One smooth body is fitted to the outlines in all three pictures.
4. The surface is cut along lamps, glass, grille, bumpers and seams. Each area has its own colour and finish, and a real step.
5. Wheels, mirrors, rails, aerial, badges and lettering are modelled as separate parts.
6. The result is reduced to four detail levels. Every car is the same model at every distance and when selected.

## Accuracy

Overlap is the outline of the full model against the picture (shared area / combined area; the ground side is left out).
Triangles are per car with four wheels: selected / within 80 m / to 300 m / beyond.

| Model | Side | Front 3/4 | Rear 3/4 | Wheelbase model / catalogue | Triangles |
|---|---|---|---|---|---|
| Kwid | 98.0 % | 98.5 % | 98.2 % | 2386 / 2422 mm | 75,364 / 4,478 / 1,480 / 776 |
| Kiger | 97.8 % | 97.9 % | 97.4 % | 2463 / 2500 mm | 80,918 / 4,570 / 1,476 / 972 |
| Triber | 98.4 % | 97.7 % | 98.5 % | 2593 / 2636 mm | 85,370 / 4,536 / 1,478 / 956 |
| Duster | 97.6 % | 96.4 % | 96.6 % | 2643 / 2657 mm | 95,540 / 4,736 / 1,480 / 1,022 |

## Limits

- One trim per model. Other variants show the same wheels and trim; paint and roof colour do follow the car.
- The wheelbase comes from the pictures, so it is slightly shorter than the catalogue figure (table above).
- The pictures show no straight front, straight rear, top or underside. Those are inferred from the 3/4 views.
- Very close up, some edges are still slightly uneven, mainly under the rear spoiler and at the Duster roof corner.
- Glass is opaque and dark; there is no interior.
- `?oldcars` shows the earlier generated cars, which are also the fallback if a model file cannot be loaded.
