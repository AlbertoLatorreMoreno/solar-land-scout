# Changelog

## Unreleased

The rules that score or discard a parcel, each change checked first against the calibration
points ([docs/CALIBRATION.md](docs/CALIBRATION.md#rules-reviewed-on-31-december-2026)):

- **A service that is down no longer empties the `VIABLE` list.** PVGIS is closed from 23
  December to 3 January, so nothing could be `VIABLE`. If only irradiation or access is missing
  and the score still reaches 70 with their worst value to be expected, the verdict stands and
  a note says so. Simulated: 94 % of the `VIABLE` come back without PVGIS and 90 % without
  OpenStreetMap, none of them wrong. A low score no longer discards if the missing data could
  save the parcel.
- **Fixed: an exact point on urban land passed for rustic if nobody gave its class.** The
  Catastro is now asked. Urban → `DESCARTAR`; no answer, a track, a street or an isolated
  building → `REVISAR` at most. 52 of the 80 urban calibration points used to be `VIABLE`; now
  none. Of the 454 real plants, 4 stand on urban parcels and are discarded, and one more goes
  to `REVISAR`.
- **Fixed: the distance to a river or livestock route was measured to the centre of its box.**
  A river passing at 50 m could be reported kilometres away. 167 of 1,148 points have one
  within 200 m and only 30 of them were warned. The cap a river put on the access score is
  gone: it told nothing apart.
- **Fixed: 1 to 2 ha could be `VIABLE`** while the detail said it fell short of the minimum
  power. `REVISAR` at most.
- **Fixed: with OpenStreetMap as the only source, protected land could be `VIABLE`.** It sees
  nearby edges, not whether the point is inside.
- **Fixed: a low score discarded even if the grid data was not firm** (official catalogue or
  power lines down), or with only OpenStreetMap for protected areas. It is now `REVISAR`.
- **Fixed: a parcel refined with the map button kept its old verdict** after a later analysis
  of the same plot. If the button had chosen another plot, that one stays and a note says so.
- **Fixed: near the border, a plot was discarded for being over 10 km from a substation** without
  looking at the other side. OpenStreetMap is now asked when the border is nearer than the
  official substation; if it knows a closer one, or does not answer, the distance is not firm.
- **Fixed: OpenStreetMap alone could discard for "inside Natura 2000"**, from the centre of a
  protected area's box. It is now `REVISAR`.
- **Fixed: a broken answer passed for good news.** A reply without its list of protected areas,
  settlements or land covers, or with elevations missing, meant "nothing here" or "flat" and was
  cached. The Junta's layer, chosen by hand, no longer says "clean" outside Andalusia.
- **New notes, which do not score:** free capacity for generation (e-Distribución's monthly
  file), livestock routes from the official inventory, and other plants within 3 km or more
  than 150 ha (*Instrucción 1/2025*). The first analysis downloads 24 MB, once.
- The preferential-flow note no longer appears for sea flooding, discards by score say so,
  every reason that holds a parcel is listed, the livestock-route layer is read whole if the server
  sends shorter pages, a long straight route in OpenStreetMap is no longer missed, the dashboard counts the plots that failed, and
  figures next to a limit get two decimals.

Four faults in `--source boe`, found in two reviews and checked against the live portal:

- **Fixed: registry texts were cached with personal data in them.** The description now goes
  through the redactor as soon as it is read, before the disk cache. The place-name lookups
  (Nominatim, Overpass) used to get any run of words from it, neighbours' names included; now
  they get only what the text introduces as a place ("paraje…", "al sitio de…"). The redactor
  is still a heuristic, so some names may remain in the cached text. Lists cached by earlier
  versions are not reused; delete `.cache/` to remove them.
- **Fixed: about one rustic property in five was skipped without a word.** Land was recognised
  by words such as "rústica" or "olivar", which many registry texts never use. The BOE's own
  category now counts too: 176 of those 176 lots are kept, up from 144. The console says how
  many auctions are left out and why, and warns about unread lots and about pages that fail
  (an incomplete list is not cached).
- **Fixed: long descriptions were lost or cut.** Fields are read from the page's table instead
  of being guessed from its text: 14 of those 176 descriptions were lost and 8 cut, now none.
- **Fixed: an auction could be firmly `VIABLE` on a parcel that did not match it.** With a
  cadastral reference, the parcel was taken as the real one without comparing anything. Now
  another municipality, or a surface more than 25 % off, makes the verdict provisional and
  `REVISAR` at most, says
  so with both figures, and keeps the parcel from being discarded unless it is too small by
  both. Of the 75 development auctions with a reference, the surface does not match in 20;
  another 17 state none, so there is nothing to compare.

Three more in the location of the parcel:

- **Fixed: a parcel number the agent read in a photo or plan counted as if the text cited it.**
  It now follows the same rules as the OCR: alone it cannot get a parcel accepted. Marking a
  wrong candidate as read, in 54 development auctions, it was accepted in 136 of 288 cases
  with a surface more than 50 % off, now in none. The price: 16 of 27 right parcels are
  accepted on such a reading instead of 26; the rest are left to choose by hand. A number
  the agent says comes from the text must be in its quote.
- **Fixed: with several parcels cited and no clear winner, the first one was taken.** The
  location is now ambiguous, with the best three to choose from.
- **Fixed: some surfaces were read from the middle of a number or a word** ("cuarenta ycinco
  metros" gave 5 m²). Three of the 236 development auction texts change, none for the worse.

- **Fixed: no parcel was found in eight towns of Cádiz** (Arcos, Jerez, Villamartín, Algar,
  Bornos, Espera, Prado del Rey and San José del Valle). The Catastro lists them in a separate
  index, with codes starting with 53.
- **Fixed: a polygon and parcel were always looked up in the configured province.** Now the
  province comes from the official town, then from the listing (new optional CSV column
  `provincia`; auctions carry it), then from the village if there is only one with that name.
  If the name exists in several provinces, the parcel is left for you to choose.
- **Every listing with an approximate location is now looked up**, not only the ten best: the
  evidence card and the cascade are free. It stops at 500 Catastro requests per run
  (`verifier.rest_requests`) and says how many listings are left.
- **The agent stops at the first plan limit.** "You've hit your session limit" was not
  recognised, and the agent was launched again for every remaining candidate.
- The cascade no longer accepts a cited parcel that the evidence card finds unlikely.
- If the Catastro does not answer, the result says so instead of "the listing has no
  reference"; if the town could be several, it names them; and "Terreno en Colmenar" in the
  town column is read as Colmenar.
- **Personal data:** phones written "6.5. 3. 9.1…", lower-case NIFs and more ways of naming
  people and companies are removed before the text reaches the agent. In 225 real texts no
  place name was lost.
- **The map server answers only its own page**, two verifications at once no longer lose one,
  and its CSV may use `;`. Plots whose analysis failed are listed as "SIN ANALIZAR" instead
  of vanishing. A server that asks for hours of waiting no longer stalls the run.
- **Auctions:** when the Catastro has the record but not the point, the doubt and the official
  area are kept; verifying from the map compares with the auction's area, not with the official
  one; and the doubt is shown in `results.csv` and on the map.
- **Fixed: "95.000" in a comma-separated CSV was read as 95 m²**, and the plot was discarded. A
  latitude such as 36.721 is no longer taken for thousands.
- A 20-character reference whose control letters do not match is never used, and the built area
  of a rustic parcel is no longer taken for its land.
- **Power grid:** with the official catalogue down, OpenStreetMap still scores but the verdict is
  not firm, village transformers do not count as substations, and a broken answer is not "none".
- When a village name exists in several provinces, the candidates come from the one nearest to
  the listing's point. If the listing cites a polygon and parcel that do not exist in the town,
  the result says so.
- **Auctions with several lots:** each lot with land is now a plot of its own, with its value and
  link; only the first one was read. Auctions that sell a share or a right (half undivided, bare
  ownership) say so and never go above REVISAR.
- **Fixed: photos given as relative paths never reached the agent**, which starts in another folder.
- Ambiguous locations show their three candidates in order, without percentages: on development
  auctions the first one averaged 27 % and was right 14 % of the time.
- **Fixed: "terreno de olivar" no longer counts as the place name EL OLIVAR** unless the text gives
  it as a place.
- Map: the location filter is refreshed after a verification, a plot that failed shows no empty
  criteria, the list's row buttons are always visible, and on phones the zoom is not covered and
  `dashboard.html` puts the map above full-width cards. Notes say "by the evidence" or "by the
  agent" instead of internal names.
- Map: on phones the grid layers open from a button instead of covering the map; a rejected
  proposal no longer says "high confidence"; areas read 5.832 m², not 5,832.
- **Coordinates written in the listing** (decimal, degrees or UTM) now count in the evidence card
  as the exact point; they were ignored there, and only decimals were read.
- **More ways of citing a parcel are read:** "pol 23 parc 12", "polígono: 5 / parcela: 7",
  "parcela catastral 118 del polígono 4", and portal addresses such as "Polígono 2, 47."; the
  last ones count as a hint, not as a statement.
- **Located by its neighbours:** when a deed gives three or more bordering parcels by polygon and
  number, the parcel (or two parcels) that touches them all and has the stated area is accepted.
- **A parcel the listing does not cite is no longer accepted on its place name alone:** it must
  measure what the listing says (±10 %) or contain its exact point. A live auction of a flat, with
  no area, had been matched to a 501 ha parcel of the same place name.
- **Fixed: rustic auctions that give the farmhouse's cadastral reference** were discarded as urban,
  with the built area as their size. The house's position is now used to look for the parcel.
- If the listing cites a parcel that does not exist in the town, no other parcel is accepted in
  its place: the candidates are left for a person to choose.
- Two new clues in the evidence card: the polygon, when the listing gives it without the parcel
  ("Polígono 37. Finca…"), and an area that matches the Catastro's to the square metre.
- An area identical to the metre within 1 km of a portal's approximate point is now enough to accept
  a parcel; on its own, without a place, it is not.
- Parcels are now found by areas copied to the metre: the only parcel of the town with the
  listing's area, or one parcel for each of the areas the text gives, when chance cannot explain
  the match (`solar_agent/exact_area.py`). The listing's point can be anywhere if the parcel
  bears the place name in the text, and the part that makes up 90 % of the property is enough.
- **Fixed: a parcel with no crop on record outranked the right one.** That is rare in most towns,
  so it weighed over 1,000 to 1 for some houses and tiny plots. It now counts neither way.
- **Fixed: "7.342 m²Parcela 61" was not read as an area.** Portals drop the space between lines.
- Parcels are also found by how they are split among crops: three or more crops with their area
  in the text, and only one parcel of that size in the town with the same proportions. Needs the
  bulk CAT files. In the 75 development auctions it accepts one more (14, none wrong). If another
  clue points to a different parcel, the location stays in doubt.
- **Fixed: the neighbour's data could pass for the property's own.** Surfaces and cadastral
  references given as a border, and the surface of the estate it was split from, no longer count.
  More wordings are recognised: "N: … S: …", "frente… derecha entrando…", "junto a la parcela",
  "con acceso por la parcela", "se segrega de", "antiguo polígono… hoy…". The agent's clues obey
  the same rule, and polygon and parcel must be in the order of the quote.
- **More surfaces are read:** "12 500 m2", "1-36-71 ha", "1'36 ha", "dos hectáreas y media", "un
  millón de metros cuadrados", "2 has y 3500 m2"; and in "45.678 m2 (4,56 ha)" the exact one wins.
  In the 154 development texts, six totals become exact; no surface, reference or parcel is lost.
- **Another town in the text** ("en el término de X", "situada en X"): the parcel is looked for in
  both towns and stays in doubt, unless the text gives its cadastral reference. The same if the
  listing's point falls more than 1 km outside its town. Tried on towns that were not the
  listing's, this removes about two thirds of the parcels accepted by mistake. The doubt also
  holds for what the agent or a duplicate listing finds, and when the town's map is missing.
- **Several parcels cited with their full reference** may add up to 25 % more or less than the
  listing says, like a single one; and when one stands out, the others are no longer dropped.
- A parcel cited only by polygon and number, which exist in almost every town, stays in doubt when
  its area contradicts the listing and neither the place name, the roads nor the point fit it.
- In a list of candidates, a house much smaller than the land for sale gives up its place.
- The benchmark no longer takes a reference with wrong control letters as the right answer.
- A parcel the listing does not cite is no longer accepted because it contains the listing's exact
  point when its area is over 10 % off.
- **Personal data, again:** full names were left in 9 of the 75 development auctions ("plot 7 of X",
  "land of X's widow", "X and a track"…); now only a title of nobility in one. IBANs are removed too. Bordering
  plots, reservoirs and streams that used to go with the names are kept. A place name that may be
  a person is no longer sent to Nominatim or the gazetteer: 2 of 188 are held back. Auction lists
  cached by earlier versions are not reused.
- **Fixed: with the gazetteer down, a village became a town with a similar name** ("San José" was
  looked up in San José del Valle). The province is now in doubt and nothing is taken for verified.
- **Auctions:** the cadastral reference field may hold two references, "RC …" or a polygon and
  parcel. Two references are now reported and looked up together; they were called miscopied, or only
  the first was read. Without the town's map neither is taken for the whole property. Text that is not a reference no longer blocks the search. An urban reference
  whose town cannot be checked no longer discards the plot, and "half of the property" is read as a
  partial sale.
- **`solar-bench esfuerzo`** counts the wrong parcels accepted when a fact is spoiled: no right
  parcel on the map, another town or another area. On development auctions that do not cite their
  parcel: 0 of 56, 2 of 295 and 2 of 205 trials ([docs/BENCHMARK.md](docs/BENCHMARK.md)).
- **Fixed: with an API key in the environment, the agent was billed to it** instead of using
  the subscription. Paid credentials are no longer passed to it.

The web map, the demo and the documentation:

- **New Localizador tab.** The public demo never showed the location verifier. Now it
  explains it with one plot advertised in four ways: two are accepted and two are not. The
  town is invented; the decisions come from the real engine, and a test fails if they change
  (`python webapp/build_locator_demo.py` regenerates it).
- **Every parcel is on the map.** Those that could not be analysed were hidden from the map
  and the list; now they are grey. Markers that share a point or overlap are spread out at
  every zoom, with a line to their real point: with 25 listings on one town centre, 24 were
  partly covered. Two exact parcels at the same point were drawn 660 m away from it.
- **Fixed: two parcels with the same number were mixed up.** A CSV without an `id` column
  numbers its rows, so `manual-1` exists in all of them. The second file's parcel was dropped,
  and a location verified for one was applied to the other.
- **Fixed: the filters changed what you typed.** Spaces disappeared from the search, and 0.85
  became 850 in "€/m²".
- **Fixed in the web map:** "Ver en mapa" failed after resizing the window from the list; a
  verification that finished took over the panel you were reading and could be launched twice;
  "Copiar enlace" copied but asked again; the verdict was cut off the list on laptops; the panels
  ran off small screens; the address kept an old parcel; the markers ignored the keyboard; and
  a property made of several parcels showed only one.
- The header adds up the MW of the viable parcels, not of the discarded ones too. The list
  shows and filters by how reliable the location is, and the CSV export includes it.
- `dashboard.html` shows the parcels that could not be analysed, and marks provisional verdicts.
- **READMEs:** the location verifier comes first, the Spanish diagram includes it, and 14
  statements that no longer matched the code are corrected, methodology included.

## 2.3.0 — December 2026 · criteria tested against real plants

- **The scoring, tested against reality** ([docs/CALIBRATION.md](docs/CALIBRATION.md),
  `python -m solar_agent.calibration`): 454 solar plants already built in Andalusia
  against 454 random rustic points. The engine ranks a plant above a random point 87 %
  of the time (81 % without the substations that may have been built for the plants and
  the lines that reach them; 82 % on 108 official plants it had never seen). Weights fitted
  to the plants do no better in unseen provinces, so the weights stay. Two rules did not
  hold up, and both change here.
- **Flood risk comes from the official maps** (`geo/flood.py`: SNCZI, served by the IGN;
  the five flood layers and the surveyed terrain in one request per point). A point that
  floods every 10 or 100 years scores 15 and is held at `REVISAR`; every 500 years, 50;
  studied and dry, 100. **Land nobody has studied, most of it, does not score**: the other
  criteria share its weight and a note says whom to ask. The old proxy, a river nearby on
  flat land, was wrong in 17 of the 21 warnings the maps can judge; it only survives as a
  warning in that note.
- **Beyond 10 km from a substation, a power line can spare the discard.** With an official
  50–400 kV line within 5 km, the parcel keeps 0 grid points but is held at `REVISAR`
  instead, with a note to ask the grid operator first. Chosen among four options with the
  bar set beforehand (`python -m solar_agent.calibration_grid options`): 16 of the 27 real
  plants the rule threw out come back, against 24 of 186 random points. Checked once on 118
  official plants set aside for that, it holds: 9 of the 12 it threw out come back.
- **Protected areas no longer hang on one server.** The European Environment Agency (EEA)
  has refused our requests since 24 December 2026. When it does not answer, the Andalusian
  government's layer of the same network (REDIAM, 37 MB, downloaded once) now does: it says
  the same at 1,143 of the 1,146 points compared. A service that fails is left alone for 10
  minutes. `--protected junta` uses only that layer.
- **Fixed: with the EEA down, protected land could look clean.** OpenStreetMap stood in, and
  it only sees an area's edge when it is within 1 km. Of 264 known points inside Natura
  2000, 85 would have escaped the discard, 29 of them as `VIABLE`; now all 264 are
  discarded. OpenStreetMap is still the last resort, and the only one outside Andalusia, but
  it can no longer call a parcel clean (no data, so `REVISAR` at most), and its answers are
  not stored as official.
- **A criterion can go without a score.** `score` is then `null` in the JSON, empty in the
  CSV and "no puntúa" in the reports and the web map. The new `needs_review` field marks
  a criterion that holds a parcel at `REVISAR`.
- **Demo data scored again.** One of the 15 demo parcels changes its verdict: Vega de Coín,
  from `VIABLE` to `REVISAR`, because nobody has studied whether it floods.

## 2.2.0 — December 2026 · location verifier

- **Location verifier, the project's agent** ([docs/AGENTS.md](docs/AGENTS.md)):
  Claude Code on the user's own subscription (no paid API) finds the real
  cadastral parcel of the best candidates, through a local MCP server
  (`solar-mcp`) with the Catastro, OpenStreetMap place names and the listing's
  photos. Automatic mode: `solar-agent --verificar [--modelo sonnet]` runs
  `claude -p` per candidate with only those tools, a turn budget and a JSON
  answer with its evidence. Manual mode: `/verificar-ubicacion` in Claude Code.
- **Evidence card** (`evidence.py`): the agent proposes, the code decides. The
  listing's text is compared with every parcel of the municipality — area,
  distance to its place names, Catastro name, boundaries, crop, buildings — and
  each piece of evidence weighs what it is worth there (probabilistic record
  linkage, Fellegi–Sunter). One parcel is accepted only at a probability of 0.90
  or more. It replaces choosing by a ±25 % area filter, which rejected right
  parcels and accepted dozens of wrong ones.
- **Named places and boundaries.** With the Catastro's bulk CAT files, which name
  every parcel, track, road and stream of a municipality, the card also measures
  the distance to the land that officially bears the text's place name and
  whether the parcel touches the very road or stream the text mentions. Every
  piece of evidence except "borders public land" is then evaluated over the
  whole municipality. Without those files, the parcel's own Catastro name is the
  evidence, with weights learnt from whole municipalities, never from the
  candidates.
- **The agent gives clues, not parcels** (`agents/clues.py`): it matches the places
  in the listing with the Catastro's official names, each with a literal quote.
  Code checks every clue and the evidence card decides again; the model never
  sees the candidates. Without CAT files, the earlier search agent runs instead.
- **The listing's map point and plans count as evidence** (`listing_signals.py`,
  `geo/plan_shape.py`): metres to the point if the portal declares it exact, the
  approximate area if it is hidden, the outline of the highlighted property
  compared with every parcel of the municipality (Pillow, no model) and the parcel
  numbers around it, copied by the clue agent. The hidden point only sorts
  candidates: it cannot be what gets a parcel accepted, and neither can the
  outline when the listing's area and point both contradict it. A note warns when
  the parcel found is under half the advertised area. New CSV columns `planos`
  and `punto`. The agent now sees the plans first and at nearly original size;
  portals put them last, beyond the four photos it used to get. The weights are
  set by hand until there are enough listings with a known answer.
- **Properties made of several parcels.** If the text cites two or more and their
  official areas add up to the listing's, they are accepted as a group. If it cites
  none, the plans can point to them: one plan per parcel, or one with all of them and
  the numbers the agent reads in it. They must touch, add up to the listing's area and
  be the only possible group.
- **The same property in several listings** (`duplicates.py`). Same municipality and the
  very same area to the square metre, if it is not a round figure: 27 such pairs in 245
  listings, none contradicting another. If one listing is not enough, the others are
  tried and the parcel found counts for all of them; they take a single N1/N2 place and
  each carries a note with the others and their prices. Their texts are never merged: a
  first version did, and it accepted a wrong parcel.
- **What surrounds the property in a plan or a screenshot** (`geo/plan_context.py`,
  Pillow, no model). The parcels whose outline is most alike, and the finalists, are
  placed where the image draws the property, and what is around is compared: with the
  IGN's PNOA orthophoto if it is an aerial view, with the Catastro's boundaries if it is
  a map. In images with a known answer, 0 of 644 wrong parcels reached the level that
  counts as a match. It also makes the photo gallery useful: listings often carry a
  screenshot with the property marked that the portal does not label as a plan, and one
  is only used if its surroundings confirm it. Switch: `verifier.plan_context`.
- **The cadastral reference printed in a photo** (`geo/ocr.py`, Tesseract, no model).
  Some galleries include the property's Catastro certificate. Only the photos that look
  like paper are read, and a full reference only counts if its two check letters match;
  without them it is a weaker clue. It enters the evidence card, and a parcel is only
  accepted because of a photo if the listing's area or exact point backs it: the
  certificate may be the neighbour's. In 97 listings, 13 galleries carry a legible one;
  with the citation hidden, 14 of 41 are placed instead of 12 and no new one is wrong.
  It replaces the OCR of the free cascade, which took the first reference it read as the
  property, unchecked, and was silently off without `pytesseract`. That package is no
  longer needed: the Tesseract program is called directly, and a warning says if it is
  missing. Switch: `geolocate.enable_ocr`.
- **Villages are resolved to their municipality** with the Andalusian gazetteer:
  portals sometimes put "Castell de Ferro" where the municipality, Gualchos, should be.
- **Ambiguous locations.** When no parcel stands out, the best three are kept
  with their probability and evidence: numbered pins on the web map and an **Es
  esta** button to pick one by hand, which is checked and re-scored like any
  other. They are also kept when the agent's own proposal is rejected.
- **Every answer is checked deterministically** before it counts: the
  reference exists, the municipality matches and, for the cascade and the agent,
  the area is within ±25 %.
- **Catastro request limit respected.** When the web service says the hourly
  limit is reached, every query pauses instead of insisting, whichever of its
  four services said so. The Catastro's bulk CAT files, if present in
  `apis.catastro_cat_dir`, are read before asking the web service
  (`geo/catastro_cat.py`). An unanswered query is no longer reported as
  "does not exist": answers are checked against the local downloads
  (`geo/catastro_local.py`) or marked as not checked, and the search agent is not
  launched while the service is cut off. If the server of the bulk downloads does not
  answer, it is left alone for 10 minutes: with nothing cached, each listing asked it
  nine times and waited about 28 minutes.
- **Provisional verdicts.** Every parcel is scored at its approximate location;
  the criteria that depend on the point score and warn but no longer discard
  until the real parcel is found. Only an area under 1 ha discards. With exact
  coordinates, every rule applies as before.
- **Candidates N1/N2** replace the old trigger (score ≥ 70 or a slope discard):
  the best by the full score plus the best by area and price per m², verified
  once each; a parcel in both lists is a double candidate (`verifier` in
  `config.yaml`).
- **Web map:** all parcels shown; hollow markers for approximate locations,
  filled for exact or verified ones; N1/N2 badges; the card shows the agent's
  evidence and the cadastral reference; the local server's button runs the
  verifier.
- **Benchmark** (`solar-bench`, [docs/BENCHMARK.md](docs/BENCHMARK.md)): the
  verifier against the free deterministic cascade on real BOE land auctions,
  with the structured cadastral reference as the hidden answer; parcels found,
  wrong parcels, no answer, turns, tokens, time and notional cost.
- **Privacy:** personal data in registry texts (owners' names, ID numbers,
  neighbours) is removed by a rule-based redactor before anything is stored or
  shown to the agent (`solar_agent/pii.py`). It also handles upper-case
  boundaries without punctuation («…GARCIA LOPEZ SUR, FINCA DE…»), boundaries
  split by full stops and «DON» in capitals. On the 327 stored auction texts, a
  pattern check for leftover names went from 39 flagged texts to 5, all of them
  false alarms («SUERTE DE TIERRA DE SECANO…»); it is still a heuristic.
- **Search by area** (`catastro_parcelas_por_superficie`, Catastro INSPIRE WFS):
  available in the MCP server and in manual mode, **off in automatic mode**
  (`verifier.area_search`). In the development pilot it took the agent from 0 to
  7 wrong parcels out of 10: every area holds dozens of parcels of similar size.
- **Stage metrics** (`solar-bench etapas`, free, no agent): clues read from
  the text → anchors in the gazetteers → candidate parcels, each measured
  against the hidden answer, to see where the search gets lost
  ([docs/BENCHMARK.md](docs/BENCHMARK.md#where-the-search-gets-lost-stage-metrics)).
  New building blocks: place names and boundaries read by rules
  (`textparse.toponyms_from_text`, `linderos_from_text`), the Andalusian
  official gazetteer (`geo/nomenclator.py`, IECA) and every parcel of a
  municipality with its geometry from the Catastro's INSPIRE ATOM download
  (`geo/catastro_atom.py`), which lets boundaries be checked geometrically.
- **Evidence evaluation** (`solar-bench pruebas`): fits the weights and
  cross-validates them leaving out each municipality; new benchmark system
  `pruebas` and a "right parcel in the top 3" column.
- **Clue agent evaluation** (`solar-bench pistas`): asks the agent only about the
  lots the rules cannot settle, can be resumed, and compares both sets of
  decisions; new benchmark system `pistas:<model>`.
- **MCP startup:** `.mcp.json` runs the project's virtual environment directly
  (no activation needed; `SOLAR_MCP` overrides it), and `claude -p` waits for the
  server before the first turn (`MCP_CONNECTION_NONBLOCKING=false`).
- **Removed:** Claude vision through the paid API (`enable_vision`, the
  `vision` extra). Reading facts from the text stays rule-based.
- **Bugs found while building the benchmark, fixed:**
  - areas written in words or as «1 ha 36 a 71 ca» were not read, nor «N metros
    con M decímetros cuadrados»; portal styles («43.914, 6 m²», «20,477 m²») were
    misread, and the text's figure (sometimes a shed's) overrode the listing's;
  - polygon and parcel written in words («parcela número dos del polígono
    diecisiete»), with typos or without the word *polígono* were not read;
  - several parcels cited together («polígono 2, parcelas 94, 150 y 151») and
    numbers glued to the next word («parcela 54hoya») were not read; «parcela 5
    del polígono 8 y parcela 3 del polígono 9» also gave parcel 3 of polygon 8;
  - a parcel the text does not cite could be accepted over the ones it does, if
    the portal's point fell on it;
  - «en 2019 ha sido inscrita» was read as 2,019 hectares;
  - polygon/parcel lookups always used the province in `config.yaml` (Málaga),
    so they failed for auctions in the other seven provinces;
  - BOE lots with a structured cadastral reference started from the town centre:
    they now start from the real parcel, with the official area; lots the
    Catastro classifies as urban are kept and discarded with that reason;
  - the ranking put a discarded parcel above a viable one when its weighted
    score was higher; it now orders by verdict, then score.

## 2.1.0 — December 2026 · public release

First public version, prepared for GitHub.

- **Data sources:** commercial listing portals removed from the public code;
  input is now a CSV of your own parcels or the land auctions published in the
  BOE (new `solar_agent/sources/boe.py`).
- **Scoring fixes:**
  - the flood criterion no longer reports "low risk" when OpenStreetMap did not
    answer;
  - a parcel can only be `VIABLE` if every criterion had real data
    (`verdict.require_complete_data`);
  - a missing surface counts as missing data.
- **Resilience:**
  - Overpass mirrors that already answered are tried first, failing ones are
    demoted and mirrors that hang are skipped for the rest of the run;
  - broken mirrors that answer HTTP 200 with an error page are detected;
  - one Overpass query per parcel instead of two;
  - POST requests are no longer retried twice at transport level.
- **Location:**
  - new `precision` column (`exacta` / `aproximada`) and place-name geocoder
    with a municipality guardrail (`geo/geocode.py`);
  - exact coordinates skip the Catastro lookup.
- **Web map:**
  - IGN basemaps (CARTO now requires an API key) with a PNOA orthophoto option;
  - fictitious demo data published on GitHub Pages;
  - private results go to a git-ignored `properties.local.js`;
  - the local server accepts only same-origin JSON requests.
- **Packaging and quality:**
  - `pyproject.toml` with a `solar-agent` command and optional extras;
  - configuration bundled in the package;
  - 90 tests without network access;
  - ruff;
  - CI on Python 3.10–3.13;
  - Claude vision is now opt-in (off by default).

## 2.0 — June 2026 · private research tool

- Seven-criterion scoring engine with official data: Andalusian Energy Agency
  substations, EEA Natura 2000, PVGIS, Open-Meteo elevation and OpenStreetMap.
- Criteria recalibrated against a technical feasibility report:
  - slope scored in bands instead of a hard cut at 15 %;
  - new flood criterion;
  - warnings for nearby settlements and livestock routes.
- Real-parcel lookup through the Catastro (cadastral reference and
  polygon/parcel), local OCR and optional Claude vision.
- Web map with the full Andalusian power grid, filters, list view and
  location refinement.
- Screened 53 real land listings from four portals in the province of Málaga.
