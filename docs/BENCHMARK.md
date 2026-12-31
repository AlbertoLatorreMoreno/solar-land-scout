# Benchmark: can the agent find the parcel?

The location verifier ([AGENTS.md](AGENTS.md)) earns its place only if it finds
real parcels that the free deterministic cascade cannot, without inventing
wrong ones, at a cost worth paying. This benchmark measures exactly that on
real Spanish land auctions, with the official cadastral reference as the hidden
answer.

## Results

<!-- LEADERBOARD:START -->
Run `20261219-190949` · split: dev · 10 rustic lots · reps: 1 · agent runs: 10 · notional cost: 0.5271 USD (paid by subscription, not by API)

| System | Parcel found (95 % CI) | Wrong parcel | No answer | Agent used | Turns / agent run | Tokens in / out per lot | p50 time per lot | Notional cost / 100 lots | Errors |
|---|---|---|---|---|---|---|---|---|---|
| `rules+catastro` | **0 %** (0 %–28 %) | 0 % | 100 % | 0 % | — | 0 / 0 | 0.0 s | $0.00 | 0 |
| `agente:haiku` | **10 %** (2 %–40 %) | 0 % | 90 % | 100 % | 10.7 | 59842 / 4423 | 51.2 s | $5.27 | 0 |

A wrong parcel is worse than no answer: the screening would run on someone else's land. `agente:*` runs the free deterministic cascade first and calls Claude Code only when the cascade has no answer; its answer counts only if it passes the deterministic check (the reference exists, the municipality matches, the area is within ±25 %).
<!-- LEADERBOARD:END -->

**What the pilot says (10 development lots, Claude Haiku, 12-turn budget).**
None of the 10 texts names its parcel, so the free cascade finds nothing. The
agent found 1 and named **no wrong parcel**: it abstained on the other 9, and
7 of those runs hit the turn budget while still searching. The parcel it found
was written like "COTO 12 PARCELA 345" (invented here: place name, polygon and
parcel without the word *polígono*), which the regex cascade misses. A run costs about 11
turns, 60 k input tokens (70 % read from cache), 4.4 k output tokens and under
a minute; Claude Code prices it at a notional $0.05. With n = 10 this measures
the cost of a run, not the accuracy: the 95 % interval for "found" is 2–40 %.

**Second pilot: a search-by-area tool made it worse.** Same 10 lots, same
model and turn budget, plus one tool: `catastro_parcelas_por_superficie`, which
lists the rustic parcels within ±25 % of the listed area around a point (Catastro
INSPIRE WFS). The agent used it 16 times on 8 lots. Result: 1 found (the same),
**7 wrong parcels** (0 before), 2 no answer; 516 k tokens instead of 643 k, and
69 s per lot instead of 44 s. The reason is visible in the traces: the place-name
search lands within 0.4–1.2 km of the real parcel, but every such box holds
11–74 parcels of similar area, and the deterministic check (municipality, area
±25 %) accepts all of them — the tool filters by the very criteria the check
tests, so the check stops protecting anything. In three lots the right parcel
was among the eight candidates returned; once, the chosen one was its 40 m
neighbour. With 0 of 10 wrong before and 7 of 10 after on the same lots, this
is not noise. The tool stays in the MCP server for manual use and is **off in
automatic mode** (`verifier.area_search: false`) until acceptance requires
evidence the tool does not filter on, measured on development data. That is now
the job of the [evidence card](AGENTS.md#the-evidence-card-code-decides-not-the-model).

## Where the search gets lost: stage metrics

The table above says whether a system found the parcel, not where it went
wrong. `solar-bench etapas` measures each stage on its own, deterministically
and for free (no agent, no subscription):

1. **Clues.** Rules read place names and boundaries (*linderos*) from the text
   ([`textparse.py`](../solar_agent/textparse.py)). Is the place name that the
   Catastro gives the right parcel among them?
2. **Anchors.** Those place names are looked up in the Andalusian official
   gazetteer (*Nomenclátor Geográfico de Andalucía*, IECA, ~232,000 names) and
   in OpenStreetMap. How far from the right parcel is the closest anchor?
3. **Candidates.** All the parcels of the municipality, with their geometry,
   come from the Catastro's INSPIRE ATOM download. Candidates are the parcels
   within 1 km of an anchor, with a compatible area and, when the text gives
   boundaries with a track, road, stream or the municipal limit, the ones that
   meet them geometrically (tracks, roads and streams are parcels numbered
   ≥ 9000 in the Catastro). Is the right parcel still in? How many are left?

If the right parcel is not among the candidates, no agent can choose it: this
is the ceiling of what the verifier can find.

<!-- STAGES:START -->
Development split, 75 rustic lots with a known parcel; 1 km around each anchor,
area within ±30 %.

| Stage | Measure | Result |
|---|---|---|
| 1 · Clues | some place name read from the text | 59 / 75 (79 %) |
| | the Catastro's place name of the right parcel is in the text (ceiling) | 33 / 75 (44 %) |
| | …and the rules extract it | 26 / 75 (35 %) |
| | boundaries with a track, road, stream or municipal limit | 22 / 75 (29 %) |
| | cadastral reference or polygon/parcel in the text | 15 / 75 (20 %) |
| 2 · Anchors | official Andalusian gazetteer within 1 km of the right parcel | 33 / 75 (44 %) |
| | OpenStreetMap within 1 km | 21 / 75 (28 %) |
| | any anchor within 500 m / 1 km / 2 km | 29 % · 49 % · 59 % |
| 3 · Candidates | right parcel within 1 km of an anchor | 37 / 75 (49 %) · median 1,027 candidates |
| | + area ±30 % | 26 / 75 (35 %) · median 84 |
| | the right parcel meets the text's boundaries: with their bearing / any bearing | 10 / 21 (48 %) · 19 / 21 (90 %) |

What it says:

* **The ceiling is low and known.** With these sources, the right parcel is
  among the candidates in at most 35 % of the lots; the agent's pilots found
  10 %. Both the selection (choosing among ~85 candidates) and the anchoring
  (half the lots have no anchor within 1 km: 16 texts name no place, 13 names
  are in no gazetteer) need work.
* **The official gazetteer beats OpenStreetMap** for rural place names: 44 %
  against 28 % of lots with an anchor within 1 km.
* **Area must be soft.** A ±30 % cut drops the right parcel in 11 of the 37
  lots where it was near an anchor: registry and Catastro areas often differ.
* **Boundaries: trust the type, not the bearing.** The right parcel borders a
  public track, road or stream in 90 % of the lots whose text says so, but on
  the stated side in only 48 %. "Borders a track" is reliable evidence; "on the
  north" is not.

Sources: Dirección General del Catastro (INSPIRE ATOM download and OVC,
accessed 20-12-2026; bulk CAT files of 22-12-2026), Nomenclátor Geográfico de Andalucía (IECA) and
OpenStreetMap contributors.
<!-- STAGES:END -->

<!-- CARD:START -->
### The evidence card and the clue agent

Development split, 75 lots, leave-one-municipality-out cross-validation: the weights that judge
a lot never saw its municipality. A parcel is accepted at p ≥ 0.90 or when an independent match
settles it ([how](AGENTS.md#the-evidence-card-code-decides-not-the-model)); otherwise the three
best are proposed for manual review.

| System | Accepted, right | Accepted, wrong | Right one among the 3 proposed | Not found, and says so | No clues or no map |
|---|---|---|---|---|---|
| Card, first version (candidates near an anchor) | 13 | 0 | 8 | 42 | 12 |
| Card, 2.2.0 (whole municipality, named places and boundaries) | 13 | 0 | 12 | 44 | 6 |
| Card 2.2.0 + clue agent (Claude Haiku) | 13 | 0 | 13 | 43 | 6 |
| **Card, current** (31 December 2026, offline, without the agent) | **14** | **0** | 12 | 43 | 6 |

What it says, bluntly:

* **No wrong parcel is accepted**, but 12 of the 14 accepted lots cite their
  parcel (reference, or polygon and parcel). The card seldom decides without a citation.
* **The clue agent added little on registry texts** (2.2.0): 1 more lot in the top three,
  within noise. It ran on 56 lots: 2.4 turns, 14 k tokens in, 4.5 k out and 34 s each.
  19 of the 44 places it names are the official place of the right parcel; 25 of 44 lie
  within 250 m of it.
* **The limit is the text.** When the card fails, tens of parcels usually fit the
  clues as well as the right one, or better. The right parcel is among the first
  10 in 33 of 75 lots.

These lots were used to design the system, so the figures are optimistic. The
`test` split has not been run.
<!-- CARD:END -->

## Portal listings

Portals add what auctions lack: a map point and, often, an area copied from the Catastro. The
measure uses 79 development listings; 31 of them give their parcel, which is the known answer. It
runs the free steps only, from the text, the stated area and the map point: **no agent, photos or
plans**. The rules were written looking at these listings, so the figures are optimistic.

| 31 December 2026 | Listings | Located, right | Located, wrong | Left in doubt |
|---|---|---|---|---|
| The listing as published, with its citation | 31 | 30 | 0 | 1 |
| The same, with the citation hidden | 31 | 15 | 0 | 16 |

Of the other 48, which do not give their parcel, 12 are located. Nobody has confirmed them, so they
do not count as right.

An earlier figure, 14 of 41 right and 1 wrong with the citation hidden, comes from **another sample,
with its plans and photos, and from before the current rules**. The two cannot be compared; the
details are in [AGENTS.md](AGENTS.md#the-reference-printed-in-a-photo).

### How sure is an accepted parcel?

It depends on what supports it:

* **The listing cites it, or gives its area to the metre:** the safest. 11 of the 15 located
  with the citation hidden have an identical area.
* **Neither:** the least certain. The parcel measures about the same (±10 %) and the place name, the
  roads or the crop fit, but a neighbour's may fit too. The 4 of those 15 like that are right.
  Even so, a rough estimate is that **between 1 in 10 and 1 in 4 of such parcels would be wrong**,
  with intervals from 3 % to more than half. It combines how often the area in a listing is not the
  Catastro's with trials like the ones below, on real and invented listings. Check the parcel before
  relying on it.

## What it accepts when it should not

Counting right answers does not say how often the locator is wrong when the right answer is out
of reach. `solar-bench esfuerzo` ([`stress.py`](../solar_agent/bench/stress.py)) spoils one fact
of each lot and counts how often **another** parcel is still accepted, by the same rules and the
same final check as `--verificar` without the agent:

* **No right parcel:** it is removed from the map of its town.
* **Another town:** the text is looked up in the towns of five other lots.
* **Another area:** the listing states a false area, between 12 % larger and double, or the
  reverse, five times per lot. The right parcel stays on the map; accepting it is not a mistake.

| Development auctions | Text cites its parcel | Lots | Trials | Wrong parcel accepted | Rate per lot (95 % CI) |
|---|---|---|---|---|---|
| No right parcel | yes | 15 | 15 | 0 | 0 % (0–20 %) |
| | no | 56 | 56 | 0 | 0 % (0–6 %) |
| Another town | yes | 15 | 73 | 3 | 4.0 % (0.5–26 %) |
| | no | 60 | 295 | 2 | 0.7 % (0.1–7 %) |
| Another area | yes | 14 | 70 | 0 | 0 % (0–21 %) |
| | no | 41 | 205 | 2 | 1.0 % (0.1–10 %) |

Measured on 31 December 2026 with the free rules, five draws per lot and **no network**: the
Catastro came from local downloads. In 175 of the 714 trials some query was left unanswered, so
those parcels were compared on fewer clues. Another 26 could not be run, because the map of the
town, or the right parcel in it, was missing.

The trials of one lot are alike, so the interval counts lots, not trials (Wilson, as if each lot
were a single trial). It is wide on purpose.

Limits:

* These are rates **given** that something is wrong, not the error rate of the locator. That also
  depends on how often it happens: in 23 of the 50 development auctions whose area can be compared
  with the map, it is more than 10 % off.
* The same lots were used to design the rules, so the figures are optimistic.
* A false area is drawn at random; a real one is often that of a neighbouring or parent property.
* [Portal listings](#portal-listings), with a map point and areas copied from the Catastro, behave
  differently, and this table has none.

## The task

Input — what a user has: the anonymised free text of a lot, its municipality
and its province. Output — the cadastral reference of the parcel. Each answer is:

| Outcome | Meaning |
|---|---|
| **found** | the reference is the lot's real parcel |
| **wrong parcel** | another parcel: worse than no answer, the screening would run on someone else's land |
| **no answer** | the system abstains, or its answer fails the deterministic check |

An agent's answer counts only if it passes the same check as in the pipeline:
the reference exists in the Catastro, its municipality matches and its area is
within ±25 % of the area read from the text. Rejected answers are logged apart.

## The data

* **Source:** lots from the [Portal de Subastas del BOE](https://subastas.boe.es/),
  the official Spanish auction portal, 2015–2026, sampled with a fixed seed across
  the eight Andalusian provinces. Their descriptions are registry Spanish —
  areas in words, place names, boundaries — the same mess as a listing, but public.
* **Answer key:** the lot's **structured** "Referencia catastral" field, validated
  against the Catastro. Systems never see it; that mimics listing portals, which
  never publish it.
* **Only rustic lots**, the land this project screens: 141 lots with a known
  parcel, **75 in the development split and 66 in the held-out test split**.
  Most texts give no direct clue (119 of the 141 name neither the reference nor
  the polygon and parcel). The development split was enlarged from 19 to 75 lots
  with `solar-bench build --require-ref --append --split dev`, which skips any
  auction or parcel already in the dataset; the test split was not touched.
* **Privacy:** texts are anonymised (`solar_agent/pii.py`) before storage, raw
  HTML is never kept, and the dataset lives in the git-ignored `bench_data/`.
  Only aggregates are published.
* **No photos.** Auctions have none, so the photo tool is not measured here.

## Systems

| System | What it does |
|---|---|
| `null`, `oracle` | sanity checks: 0 % and 100 %, or the harness is broken |
| `rules` | the 2.1.0 cascade: regex for reference and polygon/parcel + Catastro |
| `rules+catastro` | the improved cascade (areas in words, references with separators, polygon and parcel in words, the lot's province) |
| `pruebas` | the evidence card with its saved weights; if no parcel stands out it proposes three. The weights are fitted on `dev`, so here it is only meaningful on `test`; on `dev`, `solar-bench pruebas` cross-validates it |
| `pistas:haiku`, `pistas:sonnet`, `pistas:opus` | the production flow: the evidence card and, where it accepts nothing, the clue agent and the card again. Same caveat as `pruebas`; on `dev`, use `solar-bench pistas` |
| `agente:haiku`, `agente:sonnet`, `agente:opus` | the cascade first; the search agent (Claude Code with the Catastro tools) only where the cascade has no answer |

## Metrics

* **Found / wrong / no answer**, with a Wilson 95 % interval on found.
* **…of which in the top 3:** lots without an answer whose right parcel is among
  the three proposed for manual review.
* **Agent used:** share of lots where the cascade was not enough.
* **Turns per agent run**, **tokens in / out per lot**, **time per lot** (p50).
* **Notional cost per 100 lots:** what Claude Code reports as `total_cost_usd`.
  With a subscription nothing is billed per token; it is a way to compare models
  and to see how much of the plan a run uses.

## Hygiene

* **Infrastructure failures are not model failures.** Claude Code missing or
  logged out, usage limits and timeouts go to `errors.jsonl`.
* **Same world for everyone.** Every Catastro and Nominatim response is cached on
  first use (`bench_data/cache`), and the MCP server reads the same cache.
* **Development, then test once.** Prompts, tools and weights are tuned on `dev`
  only; `test` is run once for the headline, without looking at its failures.
* **Cross-validation by municipality.** On `dev`, each lot is decided with weights
  fitted without any lot of its municipality. The evidence itself uses no labels.
* **No figures from half a run.** If the Catastro stops answering, `solar-bench
  pruebas` marks the summary as incomplete and refuses to save the weights.
* **Small pilots first.** A 10-lot pilot measures the subscription usage before
  anything larger.
* **Full traces** per lot: every tool call, the agent's evidence and its answer.

## Run it

```bash
pip install -e ".[dev,agente]"                     # needs Claude Code, logged in
solar-bench run --split dev                        # free systems
solar-bench run --split dev --limit 10 --semilla 7 --systems rules+catastro,agente:haiku
solar-bench report bench_data/runs/<run_id> --publish   # table above
solar-bench etapas --split dev                     # stage metrics (free, no agent)
solar-bench pruebas                                # evidence card, cross-validated on dev
solar-bench pruebas --desde <run_dir> --guardar    # complete a run and save the weights
solar-bench esfuerzo                               # wrong parcels accepted when a fact is spoiled
solar-bench pistas --fichas <run_dir>              # clue agent on the lots the rules leave open
```

## Limitations

* **Small samples.** 75 development lots and 66 test lots: with n = 66 the 95 %
  interval is about ±12 points; the pilots used 10. Differences inside the
  intervals are not differences.
* **Auctions are not portals.** Same language, different distribution, and no
  photos; results transfer to listings only roughly. The [portal sample](#portal-listings) is
  small, and only listings that give their parcel have a known answer: they may be the easy ones.
* **The search tools are narrow on purpose.** The Catastro's "parcels near a
  point" only looks a few tens of metres around it, so the agent needs a precise
  place name to land on the right parcel.
