# Methodology

Solar Land Scout is a **pre-screening** tool: it ranks candidate parcels for a
ground-mounted photovoltaic plant (1–50 MW) so that only the promising ones go
on to a real technical study. The weights and thresholds are in
[`solar_agent/config.yaml`](../solar_agent/config.yaml); the scoring curves, in
[`solar_agent/scoring.py`](../solar_agent/scoring.py).

> 🇪🇸 Versión en español: [METODOLOGIA.md](METODOLOGIA.md)

## Input

One point per parcel (`lat`, `lon`) plus, optionally, its size, price,
municipality and the listing text. The **price is not scored**: it is a
business filter applied before screening, not a physical constraint.

A `precision` column says whether the coordinates are the real parcel
(`exacta`) or an approximation (`aproximada`, e.g. the centre of the
municipality, which is what most listing portals publish). Unknown precision is
treated as approximate.

## The seven criteria

| # | Criterion | What it measures | Data source | Weight |
|---|---|---|---|---|
| 1 | Grid connection | Distance to the nearest substation | Andalusian Energy Agency WFS (official) | **24 %** |
| 2 | Surface | Hectares → potential MW (2 ha/MW) | Listing | 18 % |
| 3 | Slope | Max slope on a 3×3 grid (150 m step) | Open-Meteo elevation (Copernicus DEM) | 15 % |
| 4 | Protected areas | Inside / near a Natura 2000 site | Natura 2000: EEA or Junta de Andalucía (official) | 14 % |
| 5 | Irradiation | Specific yield, kWh/kWp·year | PVGIS (European Commission, JRC) | 12 % |
| 6 | Flood risk | Official flood zone at the point | SNCZI flood maps (MITECO), served by the IGN | 10 % |
| 7 | Access / settlements | Distance to the nearest town | OpenStreetMap | 7 % |

### Scoring curves

| Criterion | 100 points | 0 points | Automatic discard |
|---|---|---|---|
| Grid connection | ≤ 2 km | 10 km (linear in between) | > 10 km, unless an official 50–400 kV line runs within 5 km |
| Surface | ≥ 10 ha (~5 MW) | — (2 ha scores 50) | < 1 ha |
| Slope | ≤ 5 % | 30 % (piecewise: 15 % → 70, 25 % → 30) | > 30 % (~17°) |
| Protected areas | Nothing within 1 km | Inside a site | Inside a Natura 2000 site |
| Irradiation | ≥ 1,750 kWh/kWp | ≤ 1,225 kWh/kWp | — |
| Flood risk | Studied and dry | — (floods every 500 years → 50; every 10 or 100 years → 15) | — |
| Access | Town 1.5 km away | 15 km away | — |

### From criteria to verdict

1. **Weighted average** of the seven scores (weights are normalised, so the
   result stays in 0–100 even if they are edited by hand). Land the official
   flood maps have not studied, which is most of it, has no flood score: the
   other six criteria share its weight, and a note says so.
2. **Hard fails first:** any automatic-discard rule → `DESCARTAR`.
3. **Thresholds:** ≥ 70 → `VIABLE`, 45–69 → `REVISAR`, < 45 → `DESCARTAR`.
4. **No VIABLE on incomplete data:** if any criterion could not be computed
   (a public API was down, so it got a neutral score), a parcel that would be
   `VIABLE` is downgraded to `REVISAR` and the reason is written in its notes.
   The exception: if only irradiation or access is missing and the score still
   reaches 70 with their worst value to be expected, the missing data changes
   nothing and it stays `VIABLE`. Conversely, a low score does not discard if the
   missing data could save the parcel. Unstudied flood land does not count as
   incomplete: no source has that answer.
5. **`REVISAR` at most**, whatever the score, if:
   - the point floods every 10 or 100 years (the preferential-flow zone, which lies
     inside, admits no new medium-voltage installations);
   - every substation is more than 10 km away and only a nearby power line spared it
     the discard, or the grid data is not firm (outside Andalusia or near its
     border, or the official catalogue does not answer);
   - it measures 1 to 2 ha: it falls short of the minimum power (1 MW);
   - only OpenStreetMap answers for protected areas: it sees nearby edges, not
     whether the point is inside;
   - an auction sells only a share or a right.
6. **Urban land according to the Catastro** → `DESCARTAR`: the project only
   screens rustic land. If the coordinates are exact and nobody gave the class, the
   Catastro is asked about that point. If it does not answer, or the point falls on
   a track, a street or an isolated building, the parcel is `REVISAR` at most.

### Approximate location: a provisional verdict

Six of the seven criteria depend on the point (slope, grid, protected areas,
flood risk, access, irradiation). When the coordinates are not the real parcel,
those criteria **score and warn but do not discard**, and the verdict is marked
**provisional**:

- a criterion that would discard is flagged ("would discard if this location
  were the real one") and the parcel goes to `REVISAR`;
- a low weighted score does not discard either (it also comes from the point);
- only what does not depend on the point discards: an area under 1 ha.

With exact coordinates every rule applies as above.

The pipeline also adds **notes that do not change the score**: slope between 15 % and 30
% (buildable at extra cost); a territorial-impact assessment under the *Instrucción
1/2025* (a settlement or another plant within 3 km, or over 150 ha); livestock routes
(*vías pecuarias*) within 300 m, which are public land that a plant cannot fence off
(the regional inventory or, if it does not answer, OSM); free capacity for generation at
the nearest e-Distribución substation and at the closest one with room; and land nobody
has officially studied for floods, with a warning if a river runs within 250 m on flat
ground (< 4 %). Of the other plants only those already built with 1 MW or more are
checked; that cut-off is ours, not the Instrucción's.

The verdict is also provisional, and `REVISAR` at most, when a BOE auction gives a cadastral reference that does
not match it: the Catastro puts that parcel in another municipality, or its surface differs
by more than 25 % from the one in the auction. The property may have more parcels, only part
of it may be for sale, or the reference may be wrong. The first note gives both figures, and
nothing discards the parcel except its size, when it is too small by both. If the auction
states no surface there is nothing to compare, and that alone does not make it provisional.

## Finding the real parcel

Listing portals usually geocode a plot to the centre of its municipality, which
makes the point-dependent criteria unreliable. Every parcel keeps its
provisional verdict; the best candidates are verified, with the agent if asked. The other
listings go through the free steps, until 500 Catastro requests are spent:

1. **Candidates.** N1 = the best by the full provisional score; N2 = the best by
   the score without location criteria (the area; ties broken by the lowest
   price per m²). The union is verified, without topping it up; a parcel in both
   lists is verified once and flagged as a double candidate. 5 + 5 by default
   (`verifier` in `config.yaml`).
2. **Evidence card** ([AGENTS.md](AGENTS.md#the-evidence-card-code-decides-not-the-model)): the
   text is compared with every parcel of the municipality (area, distance to its place names and
   to the land that officially bears them, boundaries, crop, buildings; and, if the listing has
   them, its map point and the outline and surroundings of the property in its plans and
   screenshots, against the PNOA orthophoto or the Catastro's boundaries, and the cadastral
   reference printed in its photos, read with Tesseract) and one is accepted only if its
   probability reaches 90 %, or if a match that chance cannot explain settles it, such as an
   area identical to the metre. A parcel the listing does not cite must also measure what it
   says (±10 %) or, if it gives no area, contain its exact point. If the property is in several
   listings, the parcel found for one counts for the others.
3. **Free deterministic cascade:** a cadastral reference in the CSV or in the
   text → Catastro OVC (`Consulta_CPMRC`); "polígono X, parcela Y" →
   (`Consulta_DNPPP`).
4. **Location verifier** (`solar-agent --verificar`): Claude Code, on the user's
   subscription, relates the places in the text and photos to the Catastro's
   official names; its clues are checked and the evidence card is computed again
   ([AGENTS.md](AGENTS.md)). Without the Catastro's bulk files it searches for the
   parcel instead.
5. **Deterministic check** of whatever was found: the reference exists, its
   municipality matches the listing and, for the cascade and the agent, its area
   is within ±25 % (the evidence card has already weighed the area).
6. **Re-scoring at the real parcel**, with its official area, where every rule can
   discard. The verdict is firm only if the listing gives an area and it matches that one
   (±25 %); if it gives none, size alone does not discard. The note
   keeps the previous provisional verdict for traceability. A parcel that cannot
   be found stays provisional and is never discarded for that; if several are
   possible, the location is *ambiguous* and the best three are listed for
   manual review.

Rows marked `exacta` skip this step.

## Design decisions

- **The weights are expert judgement, tested against reality.** The engine ranks
  the 454 solar plants already built in Andalusia above random rustic land 87 %
  of the time, and weights fitted to those plants do no better
  ([CALIBRATION.md](CALIBRATION.md)).
- **Grid distance has the highest weight.** Every kilometre of evacuation line
  costs a lot of money, so it is what really decides the economics of a plant.
- **Far from every substation is not always the end.** The automatic discard
  beyond 10 km threw out 27 of those 454 plants. A high-voltage line within 5 km
  now spares a parcel, which brings back 16 of them and 24 of the 186 random
  points it discarded. Checked once on 118 official plants set aside for that, it
  holds: 9 of the 12 it threw out come back.
- **Flood risk scores what is known, and only that.** The earlier proxy (a river
  nearby on flat land) was wrong in 17 of the 21 warnings the official maps can
  judge. Land nobody has studied does not score: any number there would claim
  something nobody knows
  ([CALIBRATION.md](CALIBRATION.md#land-nobody-has-studied-not-scored)).
- **Irradiation has a low weight.** In Andalusia it is high everywhere, so it
  barely separates one candidate from another. The reference report weighted it
  at 30 %; that was deliberately not adopted.
- **Slope is scored in bands, not with a hard cut at 15 %.** Fixed-tilt
  structures accept up to ~15–17° (27–30 %) with extra cost; the original cut
  discarded parcels that were actually buildable.
- **Graceful degradation.** If the grid service fails, the pipeline uses
  OpenStreetMap; if the EEA fails, the Junta's layer and then OpenStreetMap. Where
  there is no fallback, or it fails too, the criterion gets a neutral score and the
  result says so.

## Limitations

- **A located parcel can be the wrong one.** The least certain are those accepted without a
  citation in the listing and without an area that matches to the metre: a rough estimate is
  between 1 in 10 and 1 in 4 wrong ([benchmark](BENCHMARK.md#how-sure-is-an-accepted-parcel)).
  Check it before relying on it.
- It is a screening tool. It does **not** replace a geotechnical study, an
  environmental impact assessment, an urban-planning report or a grid access
  request.
- **Distance to a substation is not available capacity.** The capacity note is
  indicative, covers e-Distribución only and does not change the score: in December
  2026 only 98 of its 441 Andalusian substations had 1 MW or more to spare, and
  requiring it would leave almost nothing `VIABLE` without telling one site from
  another.
- **The cadastral class is not the urban-planning class.** It is read at the point,
  and only if the point is exact; municipal planning is not checked.
- **Flood risk is read at one point**, not over the whole parcel, and the
  official maps only cover the stretches with significant risk. That a parcel is
  not on them does not prove it stays dry: ask the river basin authority.
- **OSM coverage is partial** for rivers, and the course of livestock routes is
  approximate until they are officially marked out: confirm it with REVPA.
- The elevation model is coarse (~90 m), so slope describes the surroundings of
  the point, not every corner of the parcel.
- Official grid data covers **Andalusia** only; elsewhere the pipeline uses OSM
  substations with lower confidence, so the distance never discards there and the
  parcel is `REVISAR` at most.
- **A nearby power line is not a connection.** The tool does not know whether it
  has capacity or accepts a new substation: ask the grid operator first.
