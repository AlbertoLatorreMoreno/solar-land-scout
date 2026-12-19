# Methodology

Solar Land Scout is a **pre-screening** tool: it ranks candidate parcels for a
ground-mounted photovoltaic plant (1–50 MW) so that only the promising ones go
on to a real technical study. Every number below is defined in
[`solar_agent/config.yaml`](../solar_agent/config.yaml) and implemented in
[`solar_agent/scoring.py`](../solar_agent/scoring.py).

> 🇪🇸 Versión en español: [METODOLOGIA.md](METODOLOGIA.md)

## Input

One point per parcel (`lat`, `lon`) plus, optionally, its size, price,
municipality and the listing text. The **price is not scored**: it is a
business filter applied before screening, not a physical constraint.

A `precision` column tells the agent whether the coordinates are the real
parcel (`exacta`) or an approximation (`aproximada`, e.g. the centre of the
municipality, which is what most listing portals publish).

## The seven criteria

| # | Criterion | What it measures | Data source | Weight |
|---|---|---|---|---|
| 1 | Grid connection | Distance to the nearest substation | Andalusian Energy Agency WFS (official) | **24 %** |
| 2 | Surface | Hectares → potential MW (2 ha/MW) | Listing | 18 % |
| 3 | Slope | Max slope on a 3×3 grid (150 m step) | Open-Meteo elevation (Copernicus DEM) | 15 % |
| 4 | Protected areas | Inside / near a Natura 2000 site | EEA Natura 2000 (official) | 14 % |
| 5 | Irradiation | Specific yield, kWh/kWp·year | PVGIS (European Commission, JRC) | 12 % |
| 6 | Flood risk | River nearby × flat terrain (proxy) | OpenStreetMap + Open-Meteo | 10 % |
| 7 | Access / settlements | Distance to the nearest town | OpenStreetMap | 7 % |

### Scoring curves

| Criterion | 100 points | 0 points | Automatic discard |
|---|---|---|---|
| Grid connection | ≤ 2 km | 10 km (linear in between) | > 10 km |
| Surface | ≥ 10 ha (~5 MW) | — (2 ha scores 50) | < 1 ha |
| Slope | ≤ 5 % | 30 % (piecewise: 15 % → 70, 25 % → 30) | > 30 % (~17°) |
| Protected areas | Nothing within 1 km | Inside a site | Inside a Natura 2000 site |
| Irradiation | ≥ 1,750 kWh/kWp | ≤ 1,225 kWh/kWp | — |
| Flood risk | No river mapped nearby | River < 250 m on flat land (< 4 %) → 15 | — |
| Access | Town 1.5 km away | 15 km away | — |

### From criteria to verdict

1. **Weighted average** of the seven scores (weights are normalised, so the
   result stays in 0–100 even if they are edited by hand).
2. **Hard fails first:** any automatic-discard rule → `DESCARTAR`.
3. **Thresholds:** ≥ 70 → `VIABLE`, 45–69 → `REVISAR`, < 45 → `DESCARTAR`.
4. **No VIABLE on incomplete data:** if any criterion could not be computed
   (a public API was down, so it got a neutral score), a parcel that would be
   `VIABLE` is downgraded to `REVISAR` and the reason is written in its notes.

The agent also adds **notes that do not change the score**: slope between 15 %
and 30 % (buildable at extra cost), a settlement closer than 3 km (it triggers
a territorial-impact assessment under the *Instrucción 1/2025* cited by the
reference report), and livestock routes (*vías pecuarias*) mapped in OSM,
which are public land that a plant cannot fence off.

## Finding the real parcel

Listing portals usually geocode a plot to the centre of its municipality, which
makes slope and grid distance unreliable. When it matters (score ≥ 70, or a
discard caused by slope) the agent tries to find the real parcel, from cheapest
to most expensive:

1. **Cadastral reference** in the CSV or in the listing text → Catastro OVC
   (`Consulta_CPMRC`) → coordinates.
2. **"Polígono X, parcela Y"** in the text → Catastro (`Consulta_DNPPP`) →
   reference → coordinates.
3. **Local OCR** (Tesseract, free) of the listing photos and plans.
4. **Vision with Claude** (optional, paid, **off by default**): a small model
   reads the reference from an image. Images are downscaled, at most three are
   sent, the answer is short and the result is cached.

If the parcel moves, it is **re-evaluated at the real location** and the note
keeps the previous verdict for traceability. Rows marked `exacta` skip this
step.

## Design decisions

- **Grid distance has the highest weight.** Every kilometre of evacuation line
  costs a lot of money, so it is what really decides the economics of a plant.
- **Irradiation has a low weight.** In Andalusia it is high everywhere, so it
  barely separates one candidate from another. The reference report weighted it
  at 30 %; that was deliberately not adopted.
- **Slope is scored in bands, not with a hard cut at 15 %.** Fixed-tilt
  structures accept up to ~15–17° (27–30 %) with extra cost; the original cut
  discarded parcels that were actually buildable.
- **Graceful degradation.** If an official service fails, the agent falls back
  to OpenStreetMap; if that fails too, the criterion gets a neutral score and
  the result says so.

## Limitations

- It is a screening tool. It does **not** replace a geotechnical study, an
  environmental impact assessment, an urban-planning report or a grid access
  request.
- **Distance to a substation is not available capacity.** Capacity must be
  checked in the grid operators' capacity maps.
- **Rustic land is assumed.** The agent does not check the urban-planning class
  of the land; feed it rustic parcels.
- The **flood criterion is a proxy.** Confirm with SNCZI (MITECO).
- **OSM coverage is partial** for rivers and livestock routes; the authoritative
  source for the latter is REVPA (Junta de Andalucía).
- The elevation model is coarse (~90 m), so slope describes the surroundings of
  the point, not every corner of the parcel.
- Official grid data covers **Andalusia** only; elsewhere the agent uses OSM
  substations with lower confidence.
