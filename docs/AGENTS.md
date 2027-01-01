# Agent architecture: the location verifier

Solar Land Scout screens rustic land for solar plants with a deterministic
engine. There is exactly one agent in it, and it does the one job that rules
cannot do well: **finding the real cadastral parcel behind a listing**. This
page explains why that is the agentic part, how it is built, and how it is kept
honest.

> 🇪🇸 Resumen en español en [README.es.md](../README.es.md#agente-verificador-de-ubicación).

## Why location, and only location

Screening a parcel means querying six public data sources and combining seven
criteria with fixed weights. That is a fixed graph of API calls plus arithmetic,
and every result must be auditable criterion by criterion. An LLM in charge of
it would add cost, latency and run-to-run variance and buy nothing (see
Anthropic's [Building effective agents](https://www.anthropic.com/engineering/building-effective-agents)
on workflows versus agents, and [Kapoor et al., *AI Agents That Matter*](https://arxiv.org/abs/2407.01502)
on simple baselines).

Reading the listing text is not agentic either. Areas in words, the old
*ha, a, ca* format and cadastral references are parsed by rules
([`textparse.py`](../solar_agent/textparse.py)), tested case by case.

The hard part is **where the plot is**. Listing portals geocode a plot to the
centre of its town, and that point says nothing about the slope, the grid
distance or the protected areas of the plot actually for sale. Only 15 of the 75
development auction texts name their own parcel (by reference or polygon and
parcel number). The rest leave a search problem: place names, boundaries, crops,
an area that has to match, a photo of a plan. The next step depends on what the
last lookup returned, which is what an agent is for.

One part of that job was taken away from the agent: **choosing among similar
parcels**. The [second pilot](BENCHMARK.md#results) showed why. Around any place
name there are dozens of parcels of similar area, and a model asked to pick one
picks a plausible one. Weighing the evidence is arithmetic, so code does it: *the
agent proposes, the code decides*.

## How it fits in the pipeline

```mermaid
flowchart LR
    A["All parcels<br/>(approximate location)"] --> S["Deterministic score<br/>provisional verdict"]
    S --> C{{"Candidates<br/>N1 ∪ N2"}}
    C --> E["Evidence card<br/>text and photos vs every<br/>parcel of the municipality"]
    E -- "one stands out" --> D["Deterministic check<br/>exists · municipality · area"]
    E -- "none does" --> K["Free cascade<br/>RC · polygon/parcel"]
    K -- found --> D
    K -- not found --> V["Clue agent<br/>Claude Code + MCP"]
    V -- "checked clues" --> E2["Evidence card again"]
    E2 -- "one stands out" --> D
    D -- passes --> R["Re-score at the real parcel<br/>(now it can discard)"]
    E2 -- "none does" --> P["Stays provisional<br/>top 3 for manual review"]
    D -- fails --> P
```

1. **Every parcel is scored at its approximate location.** Criteria that depend
   on the point (slope, grid, protected areas, flood risk, access, irradiation)
   score and warn but **do not discard**: the verdict is *provisional*. Only
   what does not depend on the point (an area under 1 ha) discards.
2. **Candidates.** N1 = the best by the full provisional score; N2 = the best by
   the score without location criteria (the area, ties broken by €/m²). The
   union is verified; a parcel in both lists is verified once and flagged as a
   **double candidate** — it is good with and without its location. The lists
   are not topped up. Both sizes are in `config.yaml` (`verifier.n1`, `n2`;
   5 and 5 by default).
3. **The evidence card** ([below](#the-evidence-card-code-decides-not-the-model))
   compares the text with every parcel of the municipality and accepts one only
   if it clearly stands out.
4. **The free cascade:** a cadastral reference or "polígono X, parcela Y" in the
   listing, resolved against the Catastro. It no longer reads the photos: it took the
   first reference it found there as the property, unchecked. The evidence card reads
   them now, and weighs them ([below](#the-reference-printed-in-a-photo)). It is skipped
   when the text cites several parcels and the card could not tell which is the property:
   it would take the first one, which may be a neighbour's. Nor does it overrule the card
   on a cited parcel that the card finds more likely wrong than right.
5. **The agent**, only with `--verificar` and only for the candidates that
   neither of the above can place. It proposes clues, the code checks them, and
   the evidence card is computed again. It is not launched again in the same run once the
   plan's usage limit is reached, or if Claude Code is missing or signed out; the report
   says so. The other listings with an approximate location go through steps 3 and 4 too,
   those that cite a parcel first, until 500 Catastro requests are spent
   (`verifier.rest_requests`; the service cuts off at about 900 an hour).
6. **A deterministic check of whatever was found:** the reference exists and its
   municipality matches the listing. Portals sometimes give a village instead of
   its municipality; the Andalusian gazetteer (NGA) says which one it belongs to, and
   if there are several with that name in the province, none is assumed. The area must also be within ±25 % when the
   parcel comes from the cascade or the search agent; the evidence card has
   already weighed the difference, so there it is recorded but does not reject.
   If the Catastro's web service does not answer, the check uses the local
   downloads; if they do not have the parcel either, the result is "not checked",
   never "does not exist".
7. **Re-scoring at the real parcel** with the same engine; now every rule can
   discard (including "urban land according to the Catastro"). If the parcel is
   not found, the result stays provisional and is never discarded for that. If
   the evidence card had candidates, the location is reported as **ambiguous**
   with the best three, in order and with their evidence (their probabilities run about twice the real hit rate, so they are not shown); the web map shows
   them side by side and the user can pick one by hand. With `--verificar`, the agent also
   [looks at them from the air](#a-look-from-the-air), which may put one first and never
   accepts it.

## The evidence card: code decides, not the model

[`evidence.py`](../solar_agent/evidence.py) treats the problem as probabilistic
record linkage ([Fellegi and Sunter, 1969](https://doi.org/10.1080/01621459.1969.10501049)):
the listing is one record, each parcel of the municipality is another, and the
question is which pair describes the same thing.

| Evidence | From the text | From the parcel |
|---|---|---|
| area | area in words or figures | official area, in six levels from "identical" to "over 50 % apart" |
| same area to the metre | an area that is not a round number | official area, to the square metre; weighs more the larger the property, set by hand |
| polygon | the polygon, when the text gives it without the parcel; set by hand | its own polygon |
| distance | place names found in the gazetteers | metres to the closest one |
| place | every word of the text | metres to the nearest parcel that officially bears that place name (0 = its own) |
| name | every word of the text | its own place name and streets, allowing for a typo; only used without the bulk CAT files |
| named boundary | a track, road or stream mentioned by name | touches the parcel of that very track, road or stream |
| boundary | borders a track, road, stream or railway | borders a public-domain parcel |
| crop | olive grove, vineyard, dry land… | crops of its sub-parcels; none on record counts neither way |
| building | mentions a house or warehouse, or none | has buildings, or none |
| class | — | rustic or urban reference format |

An area copied to the metre can also settle it alone
([`exact_area.py`](../solar_agent/exact_area.py)): the only parcel of the town with that area,
or one parcel for each area the text gives, within 2 km of each other. If a part is missing, the
one that makes up at least 90 % of the total is enough. It counts only if fewer than 0.01
parcels (0.001 for the parts) would match by chance, given how many have a similar size, and not
if its polygon is another or the listing's point is over 5 km away. The point does not matter if
the parcel bears the place name in the text; chance is then counted among those that bear it.
When the portal's approximate point is within 1 km, the two together may take a parcel over the
threshold.

So can the way a property is split among crops: if the text gives the area of three or more («1.8 ha
arable, 1.4 ha fruit trees and the rest olive grove»), the only parcel of the town of that size (±10 %)
with the same crops in the same proportion (±2 points) is accepted. Of the parcels with three crops
in the bulk CAT files, fewer than 2 % have another like that in their town; with two crops it is 27 %,
so two are not enough. It needs the CAT file, and few texts say so much: 1 of the 75 development lots.

Portal listings can add six more, from their map point, their plans and their photos
([`listing_signals.py`](../solar_agent/listing_signals.py)):

| Evidence | From the listing | From the parcel |
|---|---|---|
| exact point | the point the advertiser declares exact (`punto=exacto`), or coordinates written in the text | metres to the point, 0 if it falls inside |
| area of the point | the approximate point of a portal that hides the address (`punto=oculto`) | metres from its centre |
| shape | the property in a plan, filled or outlined in colour, or traced in black on a grid ([`plan_shape.py`](../solar_agent/geo/plan_shape.py), Pillow, no model) | overlap of both outlines, centred and scaled |
| neighbours | the parcel numbers the clue agent copies from the plan | its own number and those around it |
| surroundings | what is seen around the property in a plan or a screenshot ([`plan_context.py`](../solar_agent/geo/plan_context.py), Pillow, no model) | the orthophoto or the boundaries around it; only for the finalists |
| printed reference | the cadastral reference on a photo of a Catastro certificate, a SIGPAC sheet or an agency's sketch ([`ocr.py`](../solar_agent/geo/ocr.py), Tesseract, no model) | its own reference |

Their `m` values are **set by hand** and conservative: there are not enough listings with a
known answer to fit them. Except with an area identical to the metre, the approximate point only
sorts candidates; it cannot be what takes a parcel over the threshold, because portals usually
derive it from the same place name the text already gives. Nor is a parcel accepted when the
listing's own area and its own point both contradict it, however similar the outline: plans
often show one parcel out of several. A point declared exact is evidence, not truth: in the
first sample, 2 of 6 were over 2 km away from the parcel cited in the same listing.

Each piece of evidence multiplies the odds by `m / u`:

* `m`: how often the **right** parcel shows it, fitted on the development lots
  with a known answer (`evidence_weights.json`).
* `u`: how often the **other parcels of that municipality** show it, counted on
  the spot and without labels. A place name shared by every candidate weighs
  nothing; an area identical to the text's, which almost no other parcel has,
  weighs a lot. Without the CAT files, what depends on the Catastro's records
  (name, crop, building) can only be counted among the candidates. The fit never
  does that: candidates are picked near the named place, so most of them bear its
  name, and learning from them would teach that the name means nothing.

**Surroundings** is what tells apart parcels with nearly the same outline. Each finalist
is placed where the image draws the property, at its scale, and the edges *outside* the
property are correlated with a reference: the IGN's PNOA orthophoto if the image is an
aerial view, the Catastro's boundaries if it is a map. The property itself is left out,
because its outline has already counted. Six parcels per image are tried, those most
alike in outline, plus the six best of the card.

* **How often it is wrong is measured, not counted on the spot:** it costs one
  orthophoto per parcel, so the whole municipality cannot be checked, and the finalists
  are picked for being alike. In images with a known answer (80 synthetic screenshots
  made from the 2010 and 2016 orthophotos and compared with today's, 9 real plans and
  253 gallery photos), 0 of 644 wrong parcels reached a correlation of 0.50 and 7
  reached 0.35. The weights use the upper 95 % bounds, 0.5 % and 2 %. The right parcel
  reached 0.50 in 53 of the 75 screenshots where it could be placed.
* **If nothing matches, nothing is subtracted.** The image may be a topographic map, a
  sketch or several parcels together, which it does not recognise.
* **The photo gallery is searched too**, because portals do not label every plan: 42 of the 97
  galleries looked at had a map or an aerial view with the property marked. A mark is a vivid
  colour found almost only there. **It finds few of them:** the colour sees the mark in 17 of
  those 42 and the surroundings confirm 5. The rest are thin or pale lines, the light green of
  Catastro certificates, a colour repeated elsewhere in the map, several parcels, or photos
  after the 40th, where no marks are looked for (3 galleries). **Its benefit is small:** in the
  41 listings of December's sample that have a gallery and cite their parcel (citation hidden,
  measured before the current rules), 13 are accepted with it and 12 without it. One of them is
  wrong in both cases: the portal's "exact" point falls in another parcel more than 1 km away
  (with the citation in view it is placed correctly). The right parcel comes first in 20 instead
  of 18. One ordinary photo, a swimming pool, passed as a screenshot of a 140 m² urban plot
  (0.507); the area kept it from being accepted. It adds about 2 seconds per listing (up to 12),
  not counting the photo downloads.
* If the IGN does not answer, it neither adds nor subtracts.

"Place" is a distance and not a yes/no because the Land Registry and the Catastro
often call the same land by different names: in development, 25 of the 44 place
names proposed by the agent were not the official one of the right parcel, but in
25 of the 44 the right parcel was within 250 m of the land that does bear it.

"Place" and "named boundary" need the bulk CAT files (see below): they give the
names of every parcel of the municipality, public roads and streams included.
With them, everything except "boundary" is evaluated over the whole municipality
instead of a shortlist.

A listing may sell several parcels as one property. If the text cites two or more and their
official areas add up to the listing's (within 5 %, or 25 % if the text gives the full reference
of them all), they are accepted as a group. If it cites the *bordering* parcels instead (three
or more, with their polygon), the one or two parcels that touch them all and have the stated
area are accepted (`enclosed_by`); in some 1,000 deeds simulated from the real parcels of three
municipalities, complete, with one neighbour missing or (in one of them) misquoted, no wrong
parcel was accepted. If the text cites none, the plans can point to them (`plan_group` in
[`listing_signals.py`](../solar_agent/listing_signals.py)):

* **one plan per parcel:** each parcel looks like the outline of a different plan
  (0.85 or more, or 0.80 if the agent also read its polygon and number there);
* **one plan with all of them:** the numbers the agent read inside the highlighted
  area, if their joint outline is the plan's and none of them is superfluous.

Either way they must touch, or be separated only by a track, and add up to the
listing's area. **The area confirms the group, it does not choose it:** there must be
a single possible group before looking at it, counting parcels that look slightly less
alike, because neighbouring terraces often have nearly the same shape. The agent's
numbers alone are never enough: in the few real plans read so far it usually added a
neighbour's.

Only one of the 58 sampled listings has such a group, so the rule was tested against
wrong answers instead: real plans in municipalities that are not theirs, and
properties built from real parcels with distorted outlines, a missing plan, a wrong
area or misread numbers. A first version accepted 0.5 % of wrong groups by shape and 4 %
by numbers; the current one, 1 in 6,824 properties with one plan per parcel (a
near-identical neighbour, with a badly distorted plan). The price is abstaining more: it
accepts about 4 in 10 of them. If a parcel has no plan and is under 5 % of the area, the
group can be accepted without it (3–4 % of the properties with a missing plan).
Damaged input is a little worse: in 3,379 built properties there were two wrong groups
when a parcel was missing from the joint plan, one with a misread number and one with
two unrelated plans.

**The same property is often in several listings**
([`duplicates.py`](../solar_agent/duplicates.py)). Two listings are the same property if
they are in the same municipality and give exactly the same area, unless it is a round
figure (a multiple of 100 m²) or they cite different parcels. In a sample of 245
listings there were 27 such pairs: none contradicted each other, and by chance 0.02 were
expected. Each listing is solved on its own and the parcel found is shared; if they
disagree, none counts. Merging their texts and plans looked better and was worse: a
listing for one parcel also carried the plan of a whole lot, and the wrong one was
accepted. Of 34 listings with a duplicate, 13 are placed instead of 6, none wrongly. That
says the pairs are right more than that the parcels are: the known answer is usually the
one the other listing cites.

A citation of the parcel (reference, or polygon and parcel) is a strong prior,
not a verdict: if everything else contradicts it, it is not accepted. Lists are read
too ("polígono 7, parcelas 21, 22 y 30"), but not ranges ("21 a 24") or the parcels a
text gives as boundaries. **A parcel the text does not cite cannot beat the ones it
does:** if the cited ones add up to the listing's area, they are the property; if not,
the location is ambiguous. With the citation in view, 30 of the 31 development listings
that give their parcel are placed and none wrongly
([benchmark](BENCHMARK.md#portal-listings)). The
probabilities include the hypothesis "none of the candidates" and the parcels
left out of the shortlist. A parcel is accepted at a probability of 0.90 or more
(`verifier.accept_p`). When the Catastro does not answer, the evidence that
depends on it neither adds nor subtracts.

**A high probability is not always enough.** These cases stay in doubt whatever the score:

* **A parcel the listing does not cite** must measure what it says (±10 %). If the listing
  gives no area, the parcel must contain its exact point and not be a house. An exact point
  makes up for a different area only if a plan shows that parcel.
* **The listing cites a parcel that does not exist in the town:** no other takes its place.
* **It is cited only by polygon and number**, which exist in almost every town, its area is
  off by a factor of over 1.6, and neither the place name, the roads nor the point put it there.
* **The town is in doubt**, because the text names another one or the listing's point falls
  more than 1 km outside it. Only a full cadastral reference settles that.

What is accepted without a citation and without an area identical to the metre is still the
least certain ([how much](BENCHMARK.md#how-sure-is-an-accepted-parcel)).

This replaces the ±25 % area filter as the way to choose. That filter rejected
right parcels, because registry and Catastro areas often differ, and accepted
dozens of wrong ones.

**The Catastro's web service has an hourly request limit.** The code respects
it: few requests at a time, a permanent disk cache, and a pause for everyone when
the service says the limit is reached. The bulk alphanumeric files (CAT format,
one per province, free from the Catastro's website with a digital certificate)
avoid the web service altogether: put them under `apis.catastro_cat_dir`, which
is git-ignored because their licence does not allow republishing them.

### The reference printed in a photo

Some galleries include the Catastro certificate of the property, its SIGPAC sheet or an
agency's sketch with the reference on it. [`ocr.py`](../solar_agent/geo/ocr.py) finds
those photos and reads them with [Tesseract](https://github.com/tesseract-ocr/tesseract),
locally and without a model. If the program is missing, one warning says so.

* **Only photos that look like paper are read:** at least 40 % of the image is light and
  almost colourless. The filter keeps the 21 gallery photos that carry a reference and
  lets through 377 of the other 1,937. Up to 100 images per listing are looked at, plans
  included, because the certificate can come late (in one listing it is the 46th photo),
  and up to 12 are read, the most paper-like first.
* **Two check letters say whether a reference was read right.** A full one (20
  characters, or the 16 of a SIGPAC sheet) ends in two letters computed from the rest,
  and one wrong digit always breaks them. If they do not match, it is discarded. The
  formula was right for the 150,667 properties of 42 municipalities in the bulk files. The
  references the clue agent reads in a photo go through the same check, and what it reads
  in photos and plans weighs the same as what the OCR reads, never as if the text said it.
* **Without check letters it is a weak clue:** a 14-character reference, or "polígono 7,
  parcela 53". One misread digit often gives another parcel that exists. Its prior is 0.1
  instead of 0.5, and it only counts if there is nothing better.
* **Read right does not mean it is the property:** it may be the neighbour's. A printed
  reference must exist in the municipality and weighs like an ambiguous citation (prior
  0.5). To be accepted because of a photo, the parcel also needs the listing to back it:
  its area is not over 50 % apart, or the exact point falls inside it.
* If the text already cites the parcel, the photos are not read. The text found in them is
  neither stored nor logged: a certificate carries the owner's name, ID number and address.

**What it adds** (December's sample of 97 listings with their photos, measured before the
current rules). By eye, 13 of the 97 galleries looked at carry a legible reference, 8 of them
with check letters. The program reads 12 right and one wrong, a parcel number with one digit
misread in a copy reduced to 640 px; at full size it reads that one right too. In the 41
listings that cite their parcel, with the citation hidden:

| | accepted, right | accepted, wrong | right parcel first | in the top 3 |
|---|---|---|---|---|
| photos not read | 12 | 1 | 20 | 21 |
| photos read | 14 | 1 | 22 | 23 |

The wrong one is the same in both rows (the "exact" point described above). In everyday
use the photos only matter when the text cites nothing: of the other 56 listings, 10 are
accepted instead of 8. It adds about 1 second per listing, 5 in the largest galleries, and
about 0.04 s per photo to look at them at full size.

**What if the photo shows another parcel?** In the 10 listings where it can be checked, the
reference was always one of the property's, so the opposite was simulated: 40 listings,
citation hidden, with a well-read reference that is not theirs. A neighbour's was accepted
in 14 of 220 tests, that of any other parcel of the municipality in 0 of 320, and that of
the parcel with the most similar area in 10 of 40. Without the backing rule they were 25, 2
and 10. Weighing it like a citation in the text (0.94) would place 27 of the 40 listings
instead of 26 when the reference is the right one, and accept 23 neighbours instead of 14,
so it stays at 0.5.

## The agent

### What it does: clues, not parcels

[`agents/clues.py`](../solar_agent/agents/clues.py) gives the model the listing
and the official names of the municipality that resemble something in it, and a
tool to look up others (`nombres_oficiales`). It answers with typed clues:

| Clue | Example (invented) |
|---|---|
| `linda_con` | "carretera de Villaltiva de la Encina" → `CR.VILLALTIVA E.-POZO AMARGO` |
| `esta_en` | "pago del Hoyo de Albar" → `ALBAR` |
| `cerca_de` | a farmhouse or landmark to look up in the gazetteers |
| `poligono_parcela`, `referencia` | read on a photo of a plan or a sign |

If the listing has **plans** (the images the portal labels as such), the agent
sees them instead of the landscape photos, up to three and at nearly original
size, with a model that reads small print better (`verifier.plan_model`). For each
one it copies three things: the polygon number, the parcel numbers inside the
highlighted property and those around it. Plans without
any colour are skipped, since they are placeholders, hand sketches or floor plans.
It does not say which parcel it is:
code looks for the one with those neighbours (`neighbours` above). If both the
polygon and an inside number are legible, they also count as a doubtful citation.

Every clue carries a literal quote. **Code checks each one** before using it: the
quote is in the listing, the name exists in the Catastro of that municipality with
the right type, it tells one place from another, and the quote contains at least
one of its distinctive words. What passes goes into the evidence card, which
decides again. The model never sees the candidates or their probabilities, so it
cannot pick a favourite, and a wrong clue is weighed like any other evidence.

If the CAT files of the province are not available there are no official names to
work with, and the earlier **search agent**
([`agents/verifier.py`](../solar_agent/agents/verifier.py)) runs instead: it looks
for the parcel with the Catastro tools below. It is not launched when the
Catastro's web service has hit its request limit, because it cannot search
without it.

Both only match names and look things up. The facts of the text (areas, crops,
citations) are still read by rules.

### A look from the air

Listings and deeds say things the Catastro has no record of: a large pond, fruit trees among
olive groves, the railway along one side. They show on an orthophoto, and recognising them
takes understanding the text. So when the location is still ambiguous,
[`agents/aerial.py`](../solar_agent/agents/aerial.py) shows the agent the PNOA orthophotos of up
to ten finalists, with the outline in red, and asks which one the text describes, if any.

* **It looks blind.** Each photo carries only a letter. The agent does not see the references,
  the areas (they are hidden in the text too) or which one the evidence card ranks first.
* **It is asked twice, separately,** with the photos in another order. Code heeds it only if both
  looks give the same parcel 0.80 or more. If the first does not, there is no second.
* **It points, it does not accept.** That parcel goes first in the list for manual review and the
  location stays ambiguous. The other three stay.

Measured with the code's own sheets and prompt on the 78 development cases that stay ambiguous
without their citation (62 auctions, 16 listings), each look by a separate Claude Opus 5.6 agent that
had only its own sheets. The right parcel was among the ten in 27:

| | |
|---|---|
| it points to the right parcel | 4 |
| it points to a wrong one | 0 |
| it points to none | 74 |

Two of the four were below the third place, so they would not have been shown. A previous run with
slightly different sheets gave 5, 0 and 73, with the same four among the five. In an earlier test with the right parcel taken away on purpose, one look alone gave 0.80 or more to none of 97 sets of
five. **These hits are too few to accept a parcel on them:** with 4 out of 4, the true rate could be
as low as 51 %. Other models have not been tried, hence `verifier.aerial_model: opus`. It costs one
or two more runs per ambiguous candidate; `verifier.aerial: false` turns it off. If the IGN does not
answer, nothing changes.

### How it runs

**Claude Code on the user's own subscription** — no API key, no pay-per-token.
The pipeline runs `claude -p` once per candidate:

| Flag | Why |
|---|---|
| `--mcp-config` + `--strict-mcp-config` | only this project's MCP server, nothing from the user's setup |
| `--tools ""` + `--allowedTools mcp__solar__…` | no shell, no files, no web: just the tools below |
| `--permission-mode dontAsk` | anything else is denied, never prompted |
| `--system-prompt-file` | a short task prompt instead of Claude Code's coding prompt |
| `--model`, `--max-turns` | configurable model (Haiku, Sonnet, Opus) and a hard turn budget |
| `--output-format json` + `--json-schema` | tokens, turns, duration and notional cost, plus a typed answer |
| `MCP_CONNECTION_NONBLOCKING=false` | in `-p` mode `--mcp-config` servers start in the background; this makes the first turn wait for the tools |

The listing text is anonymised first ([`pii.py`](../solar_agent/pii.py): owners'
names, ID numbers, neighbours). The final answer is JSON: the clues, or, for the
search agent, the cadastral reference (or `null`), coordinates, confidence and the
evidence it checked.

### Tools: a local MCP server

[`agents/mcp_server.py`](../solar_agent/agents/mcp_server.py), built on the
official MCP Python SDK (`MCPServer`, stdio). Allowed sources: the Catastro,
place names and the listing's photos. No tool gives the agent an orthophoto: comparing a plan's
surroundings is done by code, in the evidence card, and the [look from the air](#a-look-from-the-air)
gets its sheets ready made, without references.

| Tool | Source | Use |
|---|---|---|
| `catastro_parcela` | Catastro OVC | parcel by cadastral reference: class, municipality, area, polygon, parcel, place name, crops, coordinates |
| `catastro_poligono_parcela` | Catastro OVC | reference from polygon + parcel number |
| `catastro_parcelas_cercanas` | Catastro OVC | parcels within a few tens of metres of a point |
| `catastro_parcelas_por_superficie` | Catastro INSPIRE WFS | rustic parcels whose official area is within ±25 % of the listing's, in a box of up to 2 km around a point (e.g. a place name): a handful of candidates instead of hundreds of parcels |
| `nombres_oficiales` | Catastro CAT files (local) | official place, road and stream names of the municipality similar to a given one |
| `buscar_toponimo` | OpenStreetMap (Nominatim) | candidates for a place name, farmhouse, stream or track |
| `fotos_anuncio` | the listing | the listing's photos and plans, downscaled, as images |
| `validar_ubicacion` | Catastro OVC | the same deterministic check the pipeline will apply |
| `repuntuar` | the scoring engine | score at given coordinates (manual mode only: in automatic mode the pipeline re-scores) |

Every call is logged with its latency, so the pipeline and the benchmark count
what the agent did. When a service does not answer, the tool says exactly that. A
"not found" caused by the hourly limit once led the search agent to conclude that
a real parcel did not exist and that its listing was suspicious.

### Two modes

- **Automatic:** `solar-agent --csv my_listings.csv --verificar [--modelo sonnet]`.
  The web map's local server (`python webapp/server.py`) runs the same flow from
  the **Verificar ubicación** (verify location) button.
- **Manual:** open Claude Code in the repository and type
  `/verificar-ubicacion <listing>` ([`.claude/commands/verificar-ubicacion.md`](../.claude/commands/verificar-ubicacion.md)).
  The MCP server is declared in [`.mcp.json`](../.mcp.json): it runs
  `.venv/Scripts/solar-mcp.exe` (from `pip install -e ".[agente]"`), so it works
  without activating the virtual environment; on macOS or Linux, or with another
  environment, set `SOLAR_MCP` to the path of `solar-mcp` (e.g. `.venv/bin/solar-mcp`).

### Abstention is a feature

A wrong parcel is worse than none: the screening would run on someone else's
land. The prompt says so, the agent has a validation tool to check itself, and
the pipeline re-checks every answer anyway. The benchmark reports *wrong
parcel* apart from *no answer*, and counts how many of the lots without an
answer had the right parcel among the three proposed for manual review.

## What was deliberately not built

* **An LLM for the extraction of facts from the text.** Rules do it, and they
  are tested. A first version of 2.2.0 benchmarked LLM extraction through the
  paid API; it was dropped because it put the agent in the wrong place.
* **An LLM orchestrator for the scoring.** A fixed graph does it better.
* **An LLM judge.** The ground truth is the Catastro.
* **A multi-agent crew.** One listing at a time needs one agent with good tools.
* **An LLM that chooses the parcel.** Weights fitted on known answers and counts
  from the municipality do it, with a probability that can be checked. The look from the air
  only says which candidate to check first.

## Measuring it

The verifier competes against the free cascade on real BOE land auctions whose
structured cadastral reference is the hidden answer:
[docs/BENCHMARK.md](BENCHMARK.md).
