# Calibration: do the weights match where plants actually get built?

The seven weights in [`config.yaml`](../solar_agent/config.yaml) (grid 24 %,
surface 18 %, slope 15 %, protected areas 14 %, irradiation 12 %, flood 10 %,
access 7 %) are expert judgement. This document tests them against the best
public ground truth there is: **the solar plants that developers have already
built in Andalusia**. Someone ran the numbers on those sites and paid for them,
so a good screening score should rank them above random rustic land.

The first round (20 December 2026) found two rules that did not hold up: the
automatic discard beyond 10 km from a substation and the flood proxy. Both
changed on 24 December. Every figure below is for the engine as it is now,
unless it says otherwise; the [plan](#fixing-the-two-rules-plan) and
[what each change did](#fixing-the-two-rules-results) are near the end.

> 🇪🇸 Resumen en español: [README.es.md](../README.es.md#calibración-de-los-pesos)

## Summary

- **The engine ranks real plants well above random rustic land.** Against
  454 random rustic points in the same provinces, a built plant outranks a
  random point 87 % of the time: **AUC 0.872** (95 % spatial-bootstrap
  interval 0.836–0.899), up from 0.860 before the two changes. On the 108
  reserved plants, opened once, it is 0.824 (0.778–0.867). The result
  holds for small and large plants and for the 387 plants confirmed by the
  official registry (0.877).
- **Part of that is leakage through the grid.** 65 of the 485 official
  substations stand within 1 km of a plant. Removing them, and the power lines
  that end at them, lowers the AUC to **0.807**; dropping the grid criterion
  altogether gives **0.799**. So the grid adds somewhere between almost nothing
  and 0.07.
- **The weights stay as they are.** Weights fitted on seven provinces and
  tested on the eighth do no better than the expert weights (pooled AUC 0.672
  vs 0.677; gain −0.006, interval −0.045 to 0.039; better in only 5 of 8
  provinces), so the decision rule fixed beforehand is not met. Equal weights
  score 0.688: the ranking barely depends on the exact weights.
- **Flood risk now comes from the official maps.** The old proxy carried no
  signal (AUC 0.479), and 17 of the 21 warnings that the maps can judge were
  wrong. Officially, 4 of the 454 plants and 7 of the 454 random points flood;
  four in five stand on land nobody has studied. The AUC rises by 0.009, but
  three quarters of that come from just dropping the proxy. The reason for the
  change is the data, not the ranking.
- **Beyond 10 km from a substation, a power line within 5 km now spares a parcel
  the automatic discard** (`REVISAR` at most). Of the four options measured, it
  is the only one that met the bar set beforehand: 16 of the 27 plants the rule
  threw out come back, against 24 of the 186 random points. **Checked once on
  118 official sites set aside for that, it holds:** 9 of the 12 that the rule
  threw out come back.
- **What else the data says:**
  - the slope and Natura 2000 rules are well calibrated: each discards about
    1 % of real plants and 17–29 % of random rustic land;
  - the seven criteria cannot recognise urban land: 52 of 80 urban points come
    out VIABLE. What rules it out is the cadastral class, which the engine
    applies when it knows it (since 2.2.0); here every point is scored without
    it.

Details below; the generated tables are reproduced by
`python -m solar_agent.calibration analyze`.

## Data

Everything is rebuilt by one script with a fixed seed
(`python -m solar_agent.calibration build`, see [Reproduce](#reproduce)).

| Set | What | How | Size |
|---|---|---|---:|
| **Positives** | Ground-mounted PV plants ≥ 2 ha (~1 MW) | OpenStreetMap `power=plant` + `plant:source=solar`, without solar-thermal, floating or rooftop plants; one interior point per polygon (its centroid, or the most interior point if the centroid falls outside) | 454 |
| **Hard negatives** | Random rustic land without a plant | Uniform random points per province, kept only if the Catastro says rustic parcel (not a road or river, i.e. parcel number below 9000) **and** CORINE Land Cover 2018 says agricultural or natural land; at least 500 m from any OSM solar polygon and 1 km from any official PV installation ≥ 1 MW | 454 |
| Clear negatives | Inside Natura 2000 | Random points the EEA service places inside a site | 80 |
| Clear negatives | Slope > 30 % | Random points whose slope (same DEM as the engine) exceeds 30 % | 80 |
| Clear negatives | Urban land | Points within 400 m of an OSM town node that the Catastro classifies as urban | 80 |

- **Stratified by province.** Hard negatives match the positives one to one in
  every province (Sevilla 133, Granada 92, Cádiz 47, Córdoba 47, Almería 43,
  Jaén 38, Huelva 34, Málaga 20), so the comparison is between sites *within*
  the same regions, not between sunny Almería and everything else. Clear
  negatives are 10 per type and province.
- **The positives are checked against the official registry.** 387 of the
  454 OSM plants (85 %) have a point of the Andalusian Energy Agency's solar
  layer (`MIEA:csolares`) within 1 km of their polygon. The other 67 are kept
  (a polygon traced over aerial imagery is itself evidence of a built plant),
  and the results are also reported for the confirmed subset alone.
- **What the land looks like.** 449 of the 454 plants stand on parcels the
  Catastro classifies as rustic. By CORINE, 80 % of the plants are on
  farmland, mostly arable; 16 % fall on land CORINE 2018 already maps as
  artificial, mostly industrial, most likely plants that existed by 2018. The
  random rustic points are 62 % farmland, with olive groves the most common
  class, and 38 % natural land.
- **Reproducible.** Every (group, province) stratum has its own random generator
  derived from the seed. The raw downloads (OSM plants and towns, province
  outlines, the official solar, substation and power line layers) are kept in
  `output/calibration/raw/`, and every API answer goes through the engine's
  disk cache. The OSM snapshot time is recorded in `meta.json`; the power lines
  are the ones downloaded for the web map in June 2026.
- **Nothing personal or licensed is published.** The dataset stays in
  `output/` (git-ignored); this page only reports aggregates. OSM-derived data
  is ODbL, and cadastral references identify parcels, not people, but neither
  is redistributed.

## Method

1. **Score every point with the real engine.** `evaluate_parcel` runs with
   exact coordinates and a fixed 10 ha surface. The surface is the same for
   everyone, so the surface weight cannot be tested here and keeps its 18 %.
2. **AUC as the headline metric.** AUC is the probability that a randomly
   chosen plant scores above a randomly chosen negative point: 0.5 is a coin
   toss and 1.0 is perfect ranking. Two versions are reported:
   - *Engine*: the ranking the tool actually produces, with hard-rule discards
     (inside Natura 2000, slope > 30 %, substation > 10 km and no power line
     within 5 km) at the bottom. Being held at `REVISAR` moves nothing down;
   - *Weighted score*: the 0–100 weighted average alone, which is what the
     weights control.
3. **Honest intervals.** Plants cluster (around the same substations, in the
   same valleys), so points are not independent. The 95 % intervals come from
   a *spatial cluster bootstrap*: 1,000 resamples of whole ~25 km cells
   instead of individual points, so they account for that clustering instead
   of treating 900 points as independent.
4. **One criterion at a time.** AUC of each criterion's 0–100 score and, where
   it is a number, of its raw value (km, %, kWh/kWp), which shows how much
   information each scoring curve throws away. Flood risk only has a score on
   land the official maps have studied, so its AUC covers just those points.
5. **Hard-rule audit.** For each automatic-discard rule, the share of real
   plants it would have thrown out.
6. **Consistency check.** The analysis recombines the stored criteria, and it
   verifies on every point that doing so reproduces `evaluate_parcel`'s score,
   verdict and grid criterion exactly.

## Information leakage through the grid

The grid criterion has the highest weight and the most obvious leak: a plant's
evacuation substation is often built *for* that plant, which would make built
plants look close to the grid *because* they were built.

What the data says about it:

- The official substation catalogue (Andalusian Energy Agency,
  `MIEA:subestaciones`, 485 substations) only contains **grid operators'**
  substations: E-Distribución, Red Eléctrica and small distributors. Private
  step-up substations of plants are not in it, so the most direct leak does not
  exist here.
- A softer leak remains: operator substations built or extended to collect a
  cluster of plants. The catalogue has no construction dates, so it cannot be
  separated from the true signal (plants go where the grid already was).

The analysis therefore **brackets** the effect instead of guessing it:

| Scenario | What it removes | Reading |
|---|---|---|
| Original catalogue | Nothing | Upper bound: includes any leak |
| Without suspect substations | Every substation within 1 km of a plant polygon ≥ 2 ha and every power line that starts or ends at one, for all points alike | Lower bound: removes the leak and some genuine signal |
| Without the grid criterion | The criterion itself (weights renormalised) | What the other six criteria achieve alone |

The power lines joined this scenario with the rule that uses them: a line strung
to a substation built for a plant would carry the same leak.

## Fitting weights out of sample

Weights only matter for parcels that pass the hard rules, so the fit uses
plants and rustic points that pass them, with the leak-free grid scores.

- **Model:** logistic regression on the five criterion scores that vary and
  exist for every point, with coefficients constrained to be **non-negative**:
  a criterion can only add to a parcel's score, as in the engine. The normalised
  coefficients are weights. Surface (the same for all) and flood risk (no score
  on most of the land) keep the weight they have.
- **Validation:** leave one province out. Fit on seven provinces, score the
  eighth, eight times. Every AUC reported for fitted weights comes from a
  province the fit never saw.
- **Decision rule, fixed before looking at the results** (`adopt_new_weights`
  in the code): change `config.yaml` only if the pooled out-of-sample AUC
  improves by **at least 0.02**, the 95 % bootstrap interval of that gain is
  **above zero**, and the gain holds in **at least 6 of the 8 provinces**.
  Otherwise keep the expert weights and report the fitted ones as information.
- Two references are reported alongside: the current weights and **equal
  weights**. If equal weights rank as well as tuned ones, the exact weights
  matter little (the classic "flat maximum" of linear scoring rules).

## Results

All 1,148 points were scored with complete data (no criterion fell back to a
neutral score), all of them with the official substation catalogue, and the
recombined scores, verdicts and grid criteria match `evaluate_parcel` on every
point. Intervals are 95 % spatial-bootstrap intervals.

### How well the engine ranks built plants

| Plants (454) vs | Negatives | Engine (hard rules, then score) | Weighted score only |
|---|---:|---|---|
| **Random rustic land** | 454 | **0.872** (0.836–0.899) | 0.868 (0.830–0.897) |
| Rustic, farmland only (CORINE 2xx) | 283 | 0.816 (0.772–0.855) | 0.813 (0.769–0.854) |
| Inside Natura 2000 | 80 | 0.997 (0.994–0.999) | 0.993 (0.986–0.997) |
| Slope > 30 % | 80 | 0.996 (0.992–0.999) | 0.987 (0.976–0.995) |
| Urban land | 80 | 0.710 (0.627–0.784) | 0.714 (0.630–0.788) |
| All negatives | 694 | 0.882 (0.849–0.907) | 0.878 (0.844–0.904) |

- Farmland is the hard comparison: it looks like what plants are built on, and
  the AUC drops to 0.82.
- Natura 2000 and steep points are discarded by the engine's own rules on the
  engine's own data, so values close to 1 only confirm the rules are wired
  correctly.
- **Urban land is a blind spot of the criteria.** Towns are close to substations
  and flat, so the score likes them: 52 of the 80 urban points come out VIABLE.
  The cadastral class covers it: since 2.2.0 the engine discards a parcel the
  Catastro classifies as urban before scoring it. The points are scored here
  without their class, to test the criteria alone; with it, all 80 would be
  discarded, and so would the 4 plants whose point falls on an urban parcel.

The result is not an artefact of a particular kind of plant:

| Plants | n | Engine AUC vs rustic |
|---|---:|---|
| Confirmed by the official registry | 387 | 0.877 (0.845–0.906) |
| 2–10 ha | 223 | 0.857 (0.823–0.889) |
| 10–50 ha | 138 | 0.909 (0.877–0.935) |
| ≥ 50 ha | 93 | 0.851 (0.777–0.908) |

### Criterion by criterion (plants vs random rustic land)

| Criterion | Score, all points | Score, points passing the hard rules | Raw value |
|---|---|---|---|
| Grid connection | **0.817** (0.772–0.855) | 0.622 (0.554–0.691) | 0.825 (km) |
| … without suspect substations | 0.697 (0.647–0.743) | — | 0.709 (km) |
| Slope | **0.745** (0.697–0.785) | 0.626 (0.574–0.679) | 0.741 (%) |
| Protected areas | 0.659 (0.620–0.696) | 0.537 (0.495–0.581) | — |
| Access / towns | 0.654 (0.592–0.714) | 0.589 (0.514–0.663) | 0.650 (km) |
| Irradiation | 0.630 (0.574–0.679) | 0.559 (0.485–0.626) | 0.631 (kWh/kWp) |
| Flood risk (only the 187 points studied) | 0.522 (0.484–0.561) | 0.545 (0.497–0.607) | — |

- Grid and slope carry most of the signal; protected areas, access and
  irradiation add a little each.
- The scoring curves lose almost nothing: each score's AUC is within about
  0.01 of the AUC of the raw value it is computed from.
- **Flood risk does not tell plants from random land, with the official maps
  either.** On the 104 plants and 83 random points they have studied, the AUC is
  0.522, with 0.5 inside the interval; the old proxy, on those same points, had
  0.461 (0.334–0.569). That says nothing about whether the maps are right: built
  plants cannot show which projects flooding stopped.
- Once the hard rules have removed the obvious misfits, every criterion is
  weak on its own (0.54–0.63). The score's job beyond the hard rules is modest,
  which matters for how much to read into small score differences.

### Hard rules

| Automatic discard | Real plants discarded | Random rustic land discarded |
|---|---:|---:|
| Inside Natura 2000 | 1.1 % (5) | 28.6 % (130) |
| Slope > 30 % | 0.9 % (4) | 17.2 % (78) |
| Substation > 10 km and no power line within 5 km | 2.0 % (9) | 31.3 % (142) |
| … without suspect substations | 13.7 % | 40.3 % |
| Any rule | 4.0 % (18) | 52.4 % (238) |

The Natura and slope rules cost almost nothing in real plants. The grid rule
used to be the expensive one: until the power lines counted, it discarded 5.9 %
of the plants (27) and 41.0 % of the random points (186), and 20.3 % and 49.1 %
without the suspect substations.

### Verdicts

| Group | VIABLE | REVISAR | DESCARTAR |
|---|---:|---:|---:|
| Built plants | 396 (87 %) | 39 (9 %) | 19 (4 %) |
| Random rustic land | 153 (34 %) | 63 (14 %) | 238 (52 %) |
| Inside Natura 2000 | 0 | 0 | 80 |
| Slope > 30 % | 0 | 0 | 80 |
| Urban land | 52 (65 %) | 13 (16 %) | 15 (19 %) |

As a screening rule (VIABLE vs the rest), the engine keeps 87 % of the sites
that developers actually chose and lets through 34 % of random rustic land.

### Leakage

- 65 of the 485 substations (13 %) lie within 1 km of a plant polygon, all of
  them grid-operator assets (E-Distribución and/or Red Eléctrica), and 21 % of
  the plants have one that close. 218 of the 898 power lines (24 %) start or end
  at one of them.
- The signature is clear in the distance profile. With the full catalogue, a
  plant is **24 times** more likely than random land to have a substation
  within 1 km, a lift no other distance band comes near. 34 % of plants are
  within 2 km of a substation; without the suspects, 10 %.
- Median distance to the nearest substation: plants 3.2 km (5.0 without
  suspects), random rustic land 8.9 km (9.8).

| AUC, plants vs rustic | Full catalogue | Without suspect substations | Without the grid criterion |
|---|---|---|---|
| Engine | 0.872 (0.836–0.899) | 0.807 (0.765–0.842) | 0.799 (0.756–0.834) |
| Weighted score | 0.868 (0.830–0.897) | 0.807 (0.763–0.844) | 0.799 (0.756–0.833) |

So with the full catalogue, the grid criterion adds 0.07 of AUC (interval 0.04
to 0.10); after removing the suspects it adds 0.01, which cannot be told from
zero (−0.02 to 0.04). The truth is somewhere in between, and the top weight the
grid receives today rests partly on substations that may have come *after* the
plants. Fitting weights with the full catalogue gives the grid 0.20, close to
the expert's 0.24; with the leak removed, the fit gives it 0.10.

### Weights, out of sample

Fitted on plants and rustic points that pass the hard rules (386 plants,
188 rustic points, leak-free grid), each province scored by weights fitted on
the other seven:

| Held-out province | Current weights | Equal weights | Fitted weights | Plants | Rustic |
|---|---:|---:|---:|---:|---:|
| Almería | 0.618 | 0.613 | 0.603 | 35 | 11 |
| Cádiz | 0.686 | 0.719 | 0.712 | 42 | 25 |
| Córdoba | 0.649 | 0.671 | 0.718 | 41 | 16 |
| Granada | 0.784 | 0.801 | 0.749 | 78 | 36 |
| Huelva | 0.672 | 0.751 | 0.774 | 31 | 11 |
| Jaén | 0.719 | 0.648 | 0.623 | 26 | 10 |
| Málaga | 0.750 | 0.792 | 0.817 | 15 | 8 |
| Sevilla | 0.646 | 0.647 | 0.649 | 118 | 71 |
| **Pooled** | **0.677** | **0.688** | **0.672** | 386 | 188 |

Fitted minus current: **−0.006** (interval −0.045 to 0.039), better in 5 of
8 provinces. The rule needed +0.02, an interval above zero and 6 provinces:
**keep the current weights.** The first round, with the old rules, ended the
same way (−0.014, also 5 of 8).

| Criterion | Current | Fitted, all data (leak-free grid) | Range across the 8 folds |
|---|---:|---:|---|
| Slope | 0.15 | 0.29 | 0.27–0.33 |
| Access / towns | 0.07 | 0.16 | 0.11–0.18 |
| Grid connection | 0.24 | 0.10 | 0.07–0.12 |
| Irradiation | 0.12 | 0.09 | 0.01–0.12 |
| Protected areas | 0.14 | 0.08 | 0.06–0.11 |
| Flood risk | 0.10 | 0.10 (not fitted) | — |
| Surface | 0.18 | 0.18 (not testable) | — |

The fit is stable across folds and points in a clear direction (more slope
and access, less grid), yet it does not rank unseen provinces any better.
Expert, equal and fitted weights all land within 0.02 of each other. This is
the classic flat maximum of linear scoring rules: once the right criteria are
in, their exact weights hardly change the ranking.

### Thresholds

The distance and slope profiles of real plants support the engine's curves:

- **Slope:** relative to random land, plants are 2.4× more frequent at
  ≤ 5 %, 1.2× at 5–10 %, 0.95× at 10–15 %, 0.3× at 15–25 % and 0.1× or
  less above 25 %. That mirrors the engine's bands (optimal, acceptable,
  costly, discard).
- **Grid (leak-free):** 4.4× at 1–2 km, 2.3× at 2–5 km, 1.0× at 5–10 km,
  0.55× at 10–15 km and 0.28× beyond. The preference fades around 5 km, the
  economic limit the engine already reports. Plants do not stop at 10 km,
  which was the problem with the automatic discard.
- **Towns:** 1.8× between 0.5 and 3 km, 1.2× at 3–5 km, 0.7× at 5–10 km and
  0.17× at 10–15 km, in line with the access curve (best at 1.5 km, zero at
  15 km).
- **Irradiation:** plants concentrate at 1,650–1,700 kWh/kWp (1.8×). The
  1,750 reference that earns 100 points is reached by 0.2 % of the plants, so
  in practice the curve is linear over the range that occurs, and no
  information is lost.

## Recommendation

1. **Keep the weights in `config.yaml`.** The decision rule fixed before the
   results is not met: fitted weights are no better out of sample, and equal
   weights do as well as expert ones. Spending effort on finer weights would
   not change the rankings.
2. **Keep the power line rule.** It met the bar with the plants it was chosen
   with and again on the reserved sites, though it touches only 12 of them. It
   can only send a parcel to `REVISAR`, never to `VIABLE`.
3. **Keep the official flood maps, and leave unstudied land unscored.** They
   replace a proxy that was mostly wrong where it can be checked. They are silent
   on four fifths of the land, and there the score makes no claim
   ([why](#land-nobody-has-studied-not-scored)).
4. **Leave urban land to the cadastral class, not to the score** (done in
   2.2.0). On urban land the criteria are weak (AUC 0.71, and 65 % of urban
   points come out VIABLE), so the class must come first. If it is unknown
   and the point is exact, the engine asks the Catastro (since 31 December).
5. **Read scores as a first filter.** Among parcels that pass the hard rules,
   the score separates plants from random land only moderately (AUC 0.68 out
   of sample), so small score differences should not decide between two
   parcels.

## Fixing the two rules: plan

Written on 24 December 2026, **before measuring any option**; the options, the bar
and the filters are constants in `solar_agent/calibration_grid.py`. It is not a
blind plan. Three figures were already known: 16 of the 27 plants beyond 10 km are
under 10 ha, and 18 of those 27 plants and 44 of the 186 random points have an
official line within 5 km.

### More than 10 km from a substation

In every option the parcel keeps 0 grid points and can reach `REVISAR` at most.
What changes is who stops being discarded.

| Option | Who is no longer discarded | Why it might work |
|---|---|---|
| A | Everyone | Distance is a cost, not a ban |
| B | Parcels up to 10 ha (~5 MW) | They can connect at medium voltage, which the substation catalogue does not show |
| C | Parcels with an official 50–400 kV line within 5 km | A plant can evacuate into a line through its own substation; 5 km is the economic limit the engine already uses |
| D | Those of B and those of C | Both routes |

Moving the limit to 12 or 15 km is left out on purpose: that would be fitting a
threshold to this sample.

**Bar.** An option is adopted only if it meets all three:

1. it recovers at least half of the plants the rule discards today (14 of 27);
2. it lets through no more than two random points per recovered plant, the
   proportion `REVISAR` already holds (15 plants, 30 random points);
3. the engine's AUC falls by no more than 0.005, a quarter of the gain that was
   required to change the weights.

If several qualify, the one that recovers most plants wins, then the simplest. If
none does, the rule stays. Random points have no size, so B and D are computed with
all of them small and with all of them large, and the estimate weighs both by the
share of plants up to 10 ha.

**Confirmation, once.** The chosen option is then checked on 118 official plants
that the calibration has never looked at: 1 MW or more, over 1 km from any OSM
plant and from each other. Sites on urban parcels, with a rooftop name or with
incomplete data are set aside beforehand, and the result is given with and without
them. It is confirmed if it recovers at least half of the sites the rule discards
and point 2 holds in proportions; with fewer than 5 discarded sites the check is
inconclusive. If no option qualifies, these sites stay unopened for a future rule.

### Flood risk

The proxy is replaced by the official hazard maps (SNCZI, served by the IGN). They
only cover the stretches with significant risk: of the 1,148 calibration points,
counted together without separating plants from the rest, 929 (81 %) have not been
studied, 206 are studied and dry, and 13 flood.

| What the map says at the parcel's point | Flood score | Verdict |
|---|---|---|
| Floods every 10 or 100 years | 15 | `REVISAR` at most: the preferential-flow zone, which lies inside, admits no new medium-voltage installations |
| Floods only every 500 years | 50 | — |
| Studied and dry | 100 | — |
| **Not studied** | **None**: the other criteria share its weight | A note says nobody has studied it, and warns if a river runs close on flat land |
| Service down | 50, "no data" | No `VIABLE`, as today |

The change does not rest on the AUC: built plants cannot show which projects
flooding stopped. It would only be reconsidered if the engine's AUC fell by more
than 0.005.

Leaving unstudied land unscored is a proposal still to be confirmed. Everything is
therefore also computed with the alternative, a fixed 90 for unstudied land, and the
reserved sites are opened once for both. The option is chosen with the proposal.
(It was confirmed after the results, on 24 December 2026:
[not scored](#land-nobody-has-studied-not-scored).)

### Added before opening the reserved sites

The Natura 2000 service of the European Environment Agency (EEA) refuses requests
since 24 December 2026, so the reserved sites cannot get that datum from the same
source as the rest. Written before comparing anything:

- They take it from the Andalusian government's own layer of the network (REDIAM),
  only if it says the same as the EEA (inside, within 1 km or neither) at 98 % or
  more of the 1,146 calibration points where the EEA answered.
- If PVGIS does not answer either, irradiation is estimated from the five nearest
  calibration points. Tried on those points themselves, that moves the total score
  by less than 1.4 points in 95 % of the cases.
- The option, its bar and the filters stay as they were, and the sites are still
  opened only once.

## Fixing the two rules: results

Measured on 24 December 2026 with the plan above, once.

### More than 10 km from a substation

"Come back" means going from `DESCARTAR` to `REVISAR`. The changes in AUC are
paired, against the engine with the new flood criterion and the old rule.

| Option | Plants that come back (of 27) | Random points that come back (of 186) | Change in the engine's AUC | Meets the bar |
|---|---:|---:|---|---|
| A · everyone | 25 | 97 | −0.000 (−0.006 to 0.006) | No |
| B · up to 10 ha | 14 | about 48 (0 to 97) | −0.001 (−0.005 to 0.003) | No |
| **C · a line within 5 km** | **16** | **24** | +0.003 (−0.001 to 0.008) | **Yes** |
| D · B or C | 24 | about 60 (24 to 97) | +0.003 (−0.002 to 0.008) | No |

- **C is in the engine.** The others recover enough plants, but at more than two
  random points each. With a fixed 90 for unstudied flood land, C recovers 17
  plants and the same 24 points, and is again the only one that qualifies.
- **The ranking does not improve.** The AUC does not move beyond its margin of
  error. What changes is that the tool no longer tells people to drop sites like
  the ones that got built.
- **Nine plants are still discarded for the grid:** the ones without a line within
  5 km, eight of them of 10 ha or less. Of the 18 that have one, two stay out for
  other reasons: one is inside Natura 2000 and the other scores under 45.
- **Lines built for the plants do not explain it.** Without the 65 suspect
  substations and the 218 lines that reach them, the old rule would discard 92
  plants and 223 random points; another line brings back 29 of the plants and 25
  of the points. This check was added after choosing C.

**The power line hypothesis.** The first version of this report supposed that the
far plants feed a nearby line through a substation of their own. Taken literally,
that is wrong for most:

| Beyond 10 km from a substation | Plants (27) | Random points (186) |
|---|---:|---:|
| Line of 50–400 kV within 1 km | 0 | 7 |
| … within 2 km | 1 | 17 |
| … within 5 km | 18 (67 %) | 44 (24 %) |
| Median distance to the nearest line | 4.0 km | 8.9 km |

None of them stands beside a line, but they are far more likely to have one within
reach: 43 points more than random land, with an interval of 13 to 64 that allows
for their clustering. Size matters: 10 of the 11 larger than 10 ha have a line
within 5 km, and 8 of the 16 smaller ones. The small ones probably connect at
medium voltage, which is in neither catalogue. So a nearby line is a sign that
there is a grid to connect to, not proof of where a plant connects.

**Checked on the reserved sites, once: the rule holds.** Of the 118 sites, 10 are
set aside (urban parcel or rooftop name) and 108 count.

| Discarded by the old rule for the distance | Reserved sites (12) | Plants it was chosen with (27) |
|---|---:|---:|
| **Come back with C, a line within 5 km** | **9 (75 %)** | **16 (59 %)** |
| … with A, everyone | 12 | 25 |
| … with B, up to 10 ha | 2 | 14 |
| … with D, B or C | 10 | 24 |

- **It meets both conditions.** More than half of the sites come back, and they are
  8.3 % of the 108, against 5.3 % of the 454 random points. The result is the same
  with all 118 sites and with a fixed 90 for unstudied flood land.
- **Twelve cases are few.** The 95 % interval for 9 of 12 runs from 47 to 91 %. There
  are also two pairs of sites with the same power about 1 km apart, which may be the
  same plant registered twice; counting each pair once, 7 of 10 come back.
- **A rule for small plots would have failed here:** 10 of the 12 sites are of 22 MW
  or more, and B brings back only 2.
- **The three that stay out** have their nearest line 9.4, 9.8 and 10.3 km away.
- **Two data came from elsewhere.** The EEA refused the requests (HTTP 403) both
  times they were tried, so Natura 2000 comes from the Andalusian layer. It says the
  same at 1,143 of the 1,146 points compared (99.7 %), the 264 inside an area
  included; the other three have a marine area within 1 km that the layer lacks.
  PVGIS is [closed until 3 January 2027](https://joint-research-centre.ec.europa.eu/photovoltaic-geographical-information-system-pvgis/general-information/updates-and-bug-fixes_en),
  so irradiation is estimated; with the final code, that moves the total score of the
  known points by up to 1.5 points in 95 % of the cases, not 1.4. The result does not
  hang on it: eight of the nine would come back even with no points for irradiation.

**A side result, not planned beforehand.** The engine had never seen these sites. It
ranks the 108 above random rustic land 82 % of the time: AUC 0.824 (0.778–0.867),
below the 0.872 of the 454 plants. Part of the gap is the grid, since fewer of them
stand within 1 km of a substation (7 %, against 17 %): without that criterion the
figures are 0.768 and 0.799. It discards 5 of the 108 (three for the grid, one for
Natura 2000 and one for the slope); the old rule would have discarded 14.

### Flood risk

| Official map at the point | Plants (454) | Random rustic land (454) |
|---|---:|---:|
| Floods every 10 years | 3 | 2 |
| Floods every 100 years | 1 | 2 |
| Floods every 500 years | 0 | 3 |
| **In an official flood zone** | **4 (0.9 %)** | **7 (1.5 %)** |
| Studied and dry | 100 (22 %) | 76 (17 %) |
| Not studied | 350 (77 %) | 371 (82 %) |

- **The old proxy was mostly wrong where it can be checked.** It warned about 57
  plants and 16 random points. Of its 21 warnings on studied land, over all 1,148
  points, 17 were false, and it missed 9 of the 13 points that flood.
- **Most of the gain comes from dropping it.** Without any flood criterion the
  AUC would rise by 0.006 (0.002 to 0.012); with the maps, by 0.009 (0.002 to
  0.016). The difference between the two, 0.002 (−0.001 to 0.006), cannot be told
  from zero.

### Land nobody has studied: not scored

Two ways to treat it were computed:

| | Not scored (in the engine) | A fixed 90 |
|---|---|---|
| Engine's AUC | 0.872 | 0.872 |
| Plants: VIABLE / REVISAR / DESCARTAR | 396 / 39 / 19 | 401 / 35 / 18 |
| Random points | 153 / 63 / 238 | 160 / 56 / 238 |

They rank the same; what differs is what the score claims. A fixed 90 says "almost
surely dry" about land nobody has looked at. Not scoring it says nothing, and the
note tells the user whom to ask: that is why it stays unscored. It is a choice about
honesty, not accuracy. The price is paid near the thresholds: 5 plants
and 7 random points end up in `REVISAR` instead of `VIABLE`, and one plant in
`DESCARTAR` instead of `REVISAR`.

### Both changes together

| Engine's AUC, plants vs random rustic land | Full catalogue | Without suspect substations |
|---|---|---|
| Before | 0.860 (0.821–0.891) | 0.796 (0.753–0.832) |
| With the official flood maps | 0.869 (0.832–0.897) | 0.803 (0.760–0.839) |
| **With the power lines too** | **0.872 (0.836–0.899)** | **0.807 (0.765–0.842)** |
| Paired change, both | +0.0115 (0.0029 to 0.0215) | +0.0108 (0.0005 to 0.0214) |

| Verdict | Plants | Random rustic land |
|---|---|---|
| Before (VIABLE / REVISAR / DESCARTAR) | 404 / 15 / 35 | 162 / 30 / 262 |
| Now | 396 / 39 / 19 | 153 / 63 / 238 |
| `DESCARTAR` → `REVISAR` (power line nearby) | 16 | 24 |
| `VIABLE` → `REVISAR` (flood zone) | 3 | 3 |
| `VIABLE` → `REVISAR` (nobody has studied it) | 5 | 8 |
| `REVISAR` → `VIABLE` | 0 | 2 |

## Rules reviewed on 31 December 2026

Checked on the same points, for the slope and the rivers with the improvement required
written down before measuring. No reserved site was opened again. The figures above are
still those of 24 December: with these changes the calibration verdicts stay the same,
because its points are scored with 10 ha, all their data and as rustic land.

| Idea | What the points say | Decision |
|---|---|---|
| Judge the slope over the buildable area (median of 10×10 samples over 10 ha) instead of around one point | AUC −0.001 (−0.011 to 0.008); it brings back 4 plants and 10 random points, when 2 per plant was the limit | **Not adopted.** Nor did 5 to 100 ha, a fitted plane or the orientation help |
| Keep the verdict if the missing data cannot change it | Of 549 `VIABLE`, 514 stay without irradiation, 494 without access, 453 without either; none wrong, and no wrong discard | **Adopted**, only for those two criteria |
| Ask the Catastro for the class of an exact point | Urban points `VIABLE`: 52 of 80 → 0. Plants discarded: 4 of 454, and one more goes to `REVISAR`. The urban points were chosen by that class, so the first figure is true by construction | **Adopted** |
| Measure to the course of the river, not to the centre of its box | A river within 200 m: 32 points warned, 167 real. Engine's AUC 0.8716 → 0.8717 | **Adopted**, without the cap on the access score, which added nothing (−0.0005, −0.0013 to 0.0004) |
| Hold parcels whose nearest substation has no free capacity | 360 of 396 plants and 139 of 153 random points among the `VIABLE` | **Only a note**: it would empty the list without telling sites apart, and the plants themselves have probably used up that capacity |
| Hold parcels inside public forests (*montes públicos*) | 4 of 396 plants and 4 of 153 random points among the `VIABLE`; 77 MB to download | **Not adopted** |
| Discard inside regional protected areas (*RENPA*) | One random point outside Natura 2000, already discarded | **Not adopted** |

The lowest irradiation assumed, 1,513 kWh/kWp, leaves 1.5 % of the random rustic points
and no plant below, all of them discarded by another rule. It applies only in Andalusia
and with the default panel. With 2 ha instead of 10, fewer verdicts survive an outage
(56 % with both services down). River courses come from OpenStreetMap through Overture
Maps (December 2026); the capacity, from e-Distribución's file of 3 December 2026.

## Threats to validity

- **Unlabelled, not negative.** A random rustic point without a plant is not
  proof of a bad site; some are good sites nobody has built on yet. This lowers
  the AUC of *any* score by the same mechanism, so comparisons between scores
  and weights stay fair (as long as the unbuilt good sites resemble the built
  ones), but the absolute AUC understates how well the engine separates good
  land from bad.
- **Revealed preference is not viability.** Where plants stand reflects
  history as much as physics: the 2007–2008 feed-in tariffs rewarded small
  installations (many grouped into "solar orchards" on medium-voltage lines),
  the 2019–2023 boom built large plants evacuating to 220/400 kV nodes, and
  land price, ownership and grid-capacity tenders matter too. The engine scores
  physical and territorial suitability only.
- **Survivorship.** Only built plants are visible, not the projects refused
  for environmental reasons or flooding. Risk criteria (protected areas,
  flood) therefore cannot be judged by revealed preference alone; a low AUC for
  them is not a reason to drop them.
- **Measured after the fact.** Criteria are measured today, after the plants
  were built. Most inputs predate them (the elevation model is from 2011–2015,
  Natura 2000 sites from the 2000s, PVGIS is a climatology, rivers and towns
  do not move), but the substation and power line catalogues do not: hence the
  leakage bounds above.
- **Chosen and measured on the same plants.** The power line rule was picked
  with the 454 plants that show its benefit, and part of the figures were known
  when the bar was set: read them as optimistic. The reserved sites, unseen until
  the end, point the same way, but only 12 of them put the rule to the test.
- **Nobody has checked the reserved sites one by one.** They come from the official
  registry, whose points can be off. They are also another kind of site: 1 MW or
  more and missing from OSM.
- **Flood risk is read at one point.** A parcel can flood at a corner the point
  does not see. The maps cover only the stretches the authorities chose to study
  for their risk, so "studied" is not a random sample of the land.
- **OSM coverage.** Mapping is uneven across Spain and over time; 85 % of the
  OSM plants are confirmed by the official registry (see the subset results).
- **Spatial dependence.** The cluster bootstrap handles dependence within
  ~25 km; dependence at larger scales (one valley, one grid node) still makes
  the intervals somewhat optimistic.
- **What is not tested.** Surface (fixed at 10 ha), the 2 ha lower bound, the
  verdict thresholds (70 / 45, a precision–recall choice rather than a ranking
  question) and anything outside Andalusia.
- **Researcher degrees of freedom.** Buffers, radii, quotas and the decision
  rule are constants in `solar_agent/calibration.py`, fixed before the first
  full run; the options and the bar for the 10 km rule are in
  `solar_agent/calibration_grid.py`, written before measuring them.

## Reproduce

From the repository root, with the package installed (`pip install -e .`):

```bash
python -m solar_agent.calibration build     # labelled points → output/calibration/points.jsonl
python -m solar_agent.calibration prefetch  # fills the engine's disk cache (see below)
python -m solar_agent.calibration score     # evaluate_parcel per point → scored.jsonl
python -m solar_agent.calibration analyze   # metrics → report.json and report.md

python -m solar_agent.calibration_grid options   # the four options → grid_options.json
python -m solar_agent.calibration_grid natura    # Andalusian layer vs EEA → natura_check.json
python -m solar_agent.calibration_grid reserved --no-pvgis  # confirms it → grid_reserved.json
```

`build` and `prefetch` call free public APIs (Overpass, Nominatim, Catastro,
EEA, PVGIS, Open-Meteo, the Andalusian Energy Agency WFS and the IGN's flood
map service) with pauses and a disk cache; `score`, `analyze` and `options` then
run offline, in about a minute or less each.

`natura` downloads the Andalusian layer the first time (37 MB). If the EEA refuses
your requests too, that layer answers for it in `prefetch` and `score`, but then there
is nothing to compare it with.

`reserved` works only once. It downloads what the reserved sites need, one thread
per service and never from Overpass, stops at the first failure and opens
nothing until all the data is in. With `--no-pvgis` it estimates irradiation from
the calibration points instead of asking PVGIS, as in this run.

The bottleneck is Overpass. The public servers were saturated during this
run (5–40 s per query, frequent 502/504 answers, and two of the four
configured mirrors returning error pages), so `prefetch` sends the engine's *exact* context query for 5–10
points per request, split by markers, with exponential backoff. Each block is
parsed by the engine's own `parse_context` and cached under the engine's own
key, so `evaluate_parcel` reads it as if it had asked itself. A test checks
that the batched query contains each point's single query verbatim, and a
live check returned identical elements. Use `--mirror` to choose the Overpass
servers. Even so, the first run took several hours spread over two days; a
re-run with the cache in place is offline.

The tests (`tests/test_calibration.py`, `tests/test_calibration_grid.py`) run the
whole pipeline on synthetic data without network access.
