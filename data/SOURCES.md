# Vehicle data sources

`data/models.csv`, `data/variants.csv` and `data/colours.csv` are transcribed from section 3 of the user's
prompt (2026-12-10). Nothing else was added. Official Renault data, when supplied, overrides these.

- Renault Group Chennai plant page: models built, 2025 production.
- Renault India Kwid press release, July 2026.
- Autocar India: Duster variants and colour matrix, Kiger variants, Triber colours, Kiger and Duster dimensions.
- Spinny: Kwid colours and dimensions.
- CarDekho: Kiger colours.
- CarWale / V3Cars: Triber dimensions.

## Notes on the values

- **Hex colours** are approximate screen colours, not paint data.
- **Paint finish** (metallic, pearl or solid) is not confirmed for any colour; the `finish` column is empty.
- **Prices** (₹ lakh): Kwid and Duster are ex-showroom; Kiger is on-road Delhi (`price_basis` column). Triber prices are not confirmed (empty). Duster hybrid prices are introductory, valid to 31 Dec 2026.
- **Roof colours:** Kwid and Kiger use "Mystery Black" (no hex given); Triber uses "Stealth Black". For Duster the roof colour name is not confirmed.
- **Rules marked `to confirm`** in `colours.csv`:
  - Kiger: all single-tones on all trims; dual-tones on Techno and Emotion only.
  - Triber: all single-tones on all variants.
- **`trim`** in `variants.csv` is the variant name without engine or transmission. For Triber it is the variant name itself, because the source lists only variant names.
- **Out of scope:** Nissan Magnite, Gravite, Tekton and Renault Boreal.
