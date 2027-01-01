# ☀️ Solar Land Scout

**Pre-screening of land for solar PV plants in Andalusia (Spain), built on official open data.**

[![CI](https://github.com/AlbertoLatorreMoreno/solar-land-scout/actions/workflows/ci.yml/badge.svg)](https://github.com/AlbertoLatorreMoreno/solar-land-scout/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Live demo](https://img.shields.io/badge/demo-live-6366f1)](https://albertolatorremoreno.github.io/solar-land-scout/)

🇪🇸 [Leer en español](README.es.md) · 🗺️ [Live demo](https://albertolatorremoreno.github.io/solar-land-scout/) · 📐 [Methodology](docs/METHODOLOGY.md)

![Map with the official Andalusian power grid and the demo parcels](docs/img/map.jpg)

Finding land for a solar plant means checking, parcel by parcel, things a
listing never tells you: how far the nearest substation is, whether the plot
sits inside a protected area, how steep it is, how much energy it would
produce. Solar Land Scout does that first pass automatically: seven criteria
from official open data, a **0–100 score** and a verdict, **VIABLE / REVISAR /
DESCARTAR** (viable / review / discard), explained criterion by criterion.

**The hard part is knowing which plot it is.** Listings rarely say: their map
point is usually the town centre, so the slope or the grid distance would
describe someone else's land. The **location verifier** compares the listing with
every cadastral parcel of the municipality and, if none stands out, asks an agent
(Claude Code with a local MCP server) for more clues. The agent proposes, the code
checks and decides. When in doubt it does not choose: a wrong parcel is worse
than none.

| The same plot, advertised four ways | What the verifier does |
|---|---|
| Cites its polygon and parcel, and everything else agrees | ✔ Accepts it |
| Does not cite it, but gives the area to the square metre and the portal's approximate point is nearby | ✔ Accepts it |
| That same listing, citing a parcel that does not exist | ✋ Does not decide: proposes three |
| Only says "about 2 hectares" and the place name | ✋ Does not decide: proposes three |

This is the engine's real output on an invented town. The
[**Localizador** tab of the demo](https://albertolatorremoreno.github.io/solar-land-scout/?view=locator)
shows the evidence behind each decision; [real results](docs/BENCHMARK.md) are measured
on land auctions and portal listings.

![Localizador tab: a listing, what is read in it, and the three most likely parcels](docs/img/locator.jpg)

## Highlights

- **The agent does one job, the one rules cannot finish.** It matches the places in
  the listing with the Catastro's official names, always with a literal quote,
  without seeing the candidates. Without the Catastro's bulk files it searches and
  proposes a parcel instead. Either way the code checks and decides. It runs on the
  user's own Claude subscription, with no paid API ([design](docs/AGENTS.md)).
- **Measured, not claimed.** On 75 real development auctions, with the official cadastral
  reference as the hidden answer, 14 parcels accepted and none wrong; 12 of the 14 were cited in
  the text. Of 31 portal listings that give their parcel, 30 are located, and 15 when that
  citation is hidden, none wrong and without using photos or plans. The rules were written
  looking at this data, so the figures are optimistic. The least certain is what is accepted
  without a citation or an area that matches to the metre: perhaps 1 in 10 to 1 in 4 of those
  are wrong, a very rough estimate
  ([benchmark](docs/BENCHMARK.md#how-sure-is-an-accepted-parcel)). The scoring is tested against
  the [454 solar plants already built](docs/CALIBRATION.md) in Andalusia.
- **Honest about uncertainty.** With an approximate location the verdict is
  *provisional* and nothing that depends on the point can discard. A parcel is only
  VIABLE with real data for every criterion that counts. The one exception: irradiation
  or access may be missing if not even their worst value would change the verdict, and a
  note says so. What nobody has studied (flood risk, on most land) does not score.
- **Official data, not guesses.** Substations and lines from the Andalusian Energy
  Agency, Natura 2000, the government's flood maps, PVGIS solar yield and the Catastro.
- **Resilient to flaky public APIs.** Disk cache, retries, mirror rotation and
  fallback sources; if one fails, the result says so.
- **Tested without the network.** Over 2,900 tests with simulated APIs and a stand-in
  for Claude Code, CI on Python 3.10–3.13, ruff.
- **Privacy by design.** A rule-based redactor removes owners' names and ID numbers
  from registry texts before anything is stored or shown to the agent (it reduces
  exposure, it cannot promise 100 %). The repository only ships invented parcels and
  aggregate results.

## How it works

```mermaid
flowchart LR
    IN["Parcels<br/>(CSV or BOE auctions)"] --> AG{{"Screening pipeline<br/>(deterministic)"}}
    subgraph DATA["Official and open data"]
        GRID["Power grid<br/>Andalusian Energy Agency"]
        NAT["Natura 2000<br/>EEA · Junta de Andalucía"]
        PV["Solar yield<br/>PVGIS · JRC"]
        DEM["Elevation<br/>Open-Meteo"]
        OSM["Rivers, towns<br/>OpenStreetMap"]
        FLOOD["Flood zones<br/>SNCZI · IGN"]
    end
    AG --> GRID & NAT & PV & DEM & OSM & FLOOD
    AG -. "best candidates<br/>N1 ∪ N2" .-> VER["Location verifier<br/>evidence card → cascade → Claude Code + MCP"]
    VER -. "checked parcel:<br/>re-score" .-> AG
    AG --> SC["7 criteria → score 0–100<br/>+ discard rules → verdict"]
    SC --> OUT["CSV · JSON · HTML dashboard"]
    SC --> WEB["Web map with the<br/>official power grid"]
```

| Criterion | Weight | Source | Automatic discard |
|---|---|---|---|
| Grid connection (distance to substation) | 24 % | Andalusian Energy Agency (official) | > 10 km, unless a power line runs within 5 km |
| Surface → potential MW (2 ha/MW) | 18 % | Listing | < 1 ha |
| Slope | 15 % | Open-Meteo elevation | > 30 % |
| Protected areas | 14 % | Natura 2000: EEA or Junta de Andalucía (official) | Inside a site |
| Irradiation (kWh/kWp·year) | 12 % | PVGIS (JRC) | — |
| Flood risk (official flood zones) | 10 % | SNCZI maps (MITECO), served by the IGN | — |
| Access / distance to towns | 7 % | OpenStreetMap | — |

Why these weights, the scoring curves and the limitations are explained in
[docs/METHODOLOGY.md](docs/METHODOLOGY.md).

## The location verifier

Every parcel is scored where the listing puts it, usually the centre of the
town, with a provisional verdict. Then the best candidates are verified: the top
N1 by the full score and the top N2 by the score without location criteria
(area, then price per m²); a parcel in both lists is a *double candidate*, good
with and without its location. The other listings go through the first two steps,
which are free; the agent is only for the candidates.

1. **Evidence card:** the text against every parcel of the municipality (area,
   distance to its place names, Catastro name, boundaries, crop, buildings) and,
   if a photo shows a Catastro certificate, the reference printed on it. Code
   weighs the evidence and accepts a parcel only if it clearly stands out.
2. **Free cascade:** cadastral reference or "polígono X, parcela Y" in the
   listing → Catastro.
3. **Agent** (`solar-agent --verificar`), where neither has an answer:
   `claude -p` relates the places in the text and photos to the official names of
   the municipality, and the evidence card is computed again with those clues.
   This needs the Catastro's free bulk files of the province; without them, the
   agent searches for the parcel with the project's MCP tools (Catastro by
   reference, by polygon/parcel and near a point; OpenStreetMap place names).
4. **Deterministic check:** the reference exists, the municipality matches and,
   for the cascade and the search agent, the area is within ±25 %. Otherwise it
   does not count. If the Catastro does not answer, the result is "not checked",
   never "does not exist".
5. **Re-score at the real parcel**, where every rule can discard. Not found →
   still provisional, never discarded for that. Several possible parcels →
   *ambiguous*, with the best three on the map to choose by hand. With `--verificar`, the
   agent also compares the text with their aerial photos, blind and twice; if both looks agree,
   that parcel goes first. It is never accepted for that.

The same tools are available by hand: open Claude Code in the repository and
type `/verificar-ubicacion <listing>` (on macOS or Linux, first set
`SOLAR_MCP=.venv/bin/solar-mcp`). The web map's local server runs the
verifier from the **Verificar ubicación** (verify location) button. [How it is built](docs/AGENTS.md) ·
[benchmark](docs/BENCHMARK.md)

<!-- PILOT:START -->
**Pilots** (10 development lots with no reference in the text, Claude Haiku,
12-turn budget): the free cascade found 0 parcels; the agent found 1 and named
no wrong parcel, at about 11 turns, 60 k input tokens and under a minute per
run. Adding a search-by-area tool made it worse — 7 wrong parcels on the same
10 lots — because every area holds dozens of parcels of similar size and the
check accepted them; that tool is now off in automatic mode
([details](docs/BENCHMARK.md)).
<!-- PILOT:END -->

<!-- CARD:START -->
**Evidence card** (75 development lots, cross-validated, without the agent): 14 parcels
accepted, none wrong, 12 of them cited in the text; in 12 more lots the right parcel is one of
the three proposed. When it was measured, the clue agent added 1 more lot to those: on registry
texts it helps little ([details](docs/BENCHMARK.md)). **Stress test:** with a fact spoiled on
purpose, in auctions that do not cite their parcel, a wrong one was accepted in 0 of 56 trials
with the right parcel off the map, 2 of 295 in another town and 2 of 205 with another area
([details](docs/BENCHMARK.md#what-it-accepts-when-it-should-not)).
<!-- CARD:END -->

## Quickstart

Requires Python 3.10+ and an internet connection (the data sources are public
APIs; no API keys are needed).

```bash
git clone https://github.com/AlbertoLatorreMoreno/solar-land-scout.git
cd solar-land-scout
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .

solar-agent --csv examples/sample_parcels.csv
```

The ranking is printed in the console (the output is in Spanish) and saved to
`output/`: `results.csv`, `results.json` and a self-contained `dashboard.html`.
Excerpt:

```text
#1  ✅  VIABLE  —  PUNTUACIÓN: 77.3/100
    Parcela demo · Vega de Antequera  [Antequera]
    18.0 ha · 162.000 € · ~9.0 MW  (37.0350, -4.6200)
      Superficie                 ██████████ 100.0/100  · 18.0 ha → ~9.0 MW potenciales
      Pendiente                  ███████░░░  69.6/100  · 15.1% (elev. 556.0 m) — elevada (construible con sobrecoste de explanación)
      Irradiación                ███████░░░  70.5/100  · 1595 kWh/kWp/año (irrad. plano 2063 kWh/m²)
      Conexión a red             ██████░░░░  57.6/100  · subestación «ANTEQUER» 66 kV a 5.4 km — supera el límite económico recomendado
      Espacios protegidos        ██████████ 100.0/100  · Sin Red Natura/espacios protegidos en el radio de alerta
      Acceso / núcleos           ███████░░░  69.1/100  · Núcleo más cercano: Antequera a 5.7 km
      Inundabilidad              ·········· no puntúa  · Sin estudiar en el mapa oficial: no puntúa
      ⚠ Pendiente 15-30%: construible pero con sobrecoste de explanación/estructura.
      ⚠ Nadie ha estudiado oficialmente si aquí se inunda, y la puntuación no lo cuenta: pregunta al organismo de cuenca.

…

#3  ❌  DESCARTAR  —  PUNTUACIÓN: 67.9/100
    Parcela demo · Laguna de Fuente de Piedra  [Fuente de Piedra]
      Espacios protegidos        ░░░░░░░░░░   0.0/100  · ⛔ DENTRO de Red Natura: Laguna de Fuente de Piedra [ES0000033] — ZEPA + LIC/ZEC
      ⚠ Descarte automático por Espacios protegidos: ⛔ DENTRO de Red Natura: Laguna de Fuente de Piedra [ES0000033] — ZEPA + LIC/ZEC
…
```

Other ways to use it:

```bash
solar-agent --csv my_parcels.csv            # your own parcels (see examples/template.csv)
solar-agent --source boe --provincia malaga  # land currently auctioned in the BOE
solar-agent --csv my_parcels.csv --verificar # + the location verifier (Claude Code)
python webapp/build_data.py --results "output/results*.json"
python webapp/server.py                      # web map at http://localhost:8123
```

### Input format

A CSV with `id,title,lat,lon,size_m2,price_eur,municipality,url` (only `lat`
and `lon` are required). Optional columns: `precision` (`exacta` /
`aproximada`; unknown means approximate), `descripcion`, `ref_catastral`, `fotos`
and `planos` (image URLs separated by `;`; `planos` are the ones the portal labels
as plans, though screenshots with the property marked are also looked for in `fotos`),
`punto` (`exacto` / `oculto`: what the portal says about the listing's map
point) and `provincia` (for villages whose name exists in several provinces), used to locate the real parcel. Spanish Excel exports (`;` and decimal
commas) are detected automatically.

## The web map

The [live demo](https://albertolatorremoreno.github.io/solar-land-scout/) shows the
whole Andalusian power grid (lines by voltage and ~480 substations) together
with the evaluated parcels; those that share a point are spread out so that all of
them are visible. It has a list view with filters and CSV export, a detail panel with
the seven criteria, deep links, an orthophoto basemap and the **Localizador** tab,
which explains the location verifier with an invented example.

![Detail of a parcel with its seven criteria](docs/img/detail.jpg)

The demo parcels are **fictitious**, but they are scored by the real engine
against real data. In the original study (June 2026) the pipeline screened
**53 real land listings** from four portals in the province of Málaga and
flagged 11 as viable; those listings are not published because of the portals'
terms of use. One of them shows why locating the real parcel matters: the
listing position scored 80/100, but the actual plot, found through its
cadastral reference, has a 27 % slope and dropped to 70.

## Project structure

```text
solar_agent/            Python package (CLI: solar-agent)
├── cli.py              command line interface
├── verification.py     candidates → cascade / agent → deterministic check → re-score
├── evidence.py         evidence card: the listing against every parcel of the municipality
├── exact_area.py       parcels singled out by an area that matches to the metre
├── listing_signals.py  evidence from the listing's map point, plans and photos
├── duplicates.py       the same property in several listings
├── agents/             location verifier
│   ├── clues.py        clue agent: official names behind the listing's words, and their checks
│   ├── verifier.py     Claude Code (claude -p) runner, prompt and answer parsing
│   ├── mcp_server.py   local MCP server with the tools (CLI: solar-mcp)
│   ├── tools.py        Catastro, place names, photos, check and re-score
│   └── extract.py      deterministic cascade (the benchmark baselines)
├── bench/              benchmark: dataset builder, runner, report (CLI: solar-bench)
├── calibration.py      test of the scoring against built plants (python -m solar_agent.calibration)
├── calibration_grid.py options tested for the 10 km rule, and how the chosen one is confirmed
├── stats.py            AUC, spatial bootstrap and weight fitting, no dependencies
├── pii.py              removal of personal data from registry texts
├── textparse.py        Spanish areas, land class and cadastral references
├── scoring.py          the 7 criteria, discard rules, verdict and N1/N2 candidates
├── models.py           Parcel, CriterionScore, ViabilityResult
├── config.py           loads config.yaml, or your own
├── config.yaml         weights, thresholds and API endpoints
├── report.py           console, CSV and JSON reports
├── dashboard.py        self-contained HTML dashboard (Leaflet)
├── geo/                one module per data source
│   ├── grid.py         substations (official WFS, OSM fallback) and official power lines
│   ├── flood.py        official flood zones (SNCZI maps, served by the IGN)
│   ├── protected.py    Natura 2000 (EEA; the Junta's layer and OSM as fallbacks)
│   ├── region.py       outline of Andalusia, where that layer is valid
│   ├── irradiation.py  PVGIS
│   ├── terrain.py      slope from Open-Meteo elevation
│   ├── context.py      rivers, towns, livestock routes (Overpass)
│   ├── entorno.py      surroundings that only warn: grid capacity, livestock routes, other plants
│   ├── catastro_clase.py  rustic or urban class at a point (Catastro)
│   ├── geocode.py      place-name geocoding with municipality guardrail
│   ├── geolocate.py    Catastro OVC client and the free cascade (reference, polygon/parcel)
│   ├── catastro_atom.py   every parcel of a municipality (INSPIRE download)
│   ├── catastro_cat.py    parcel records from the bulk CAT files
│   ├── catastro_local.py  one parcel from those downloads, without the web service
│   ├── municipios.py   Andalusian municipalities and name matching
│   ├── nomenclator.py  official Andalusian gazetteer (rural place names)
│   ├── plan_shape.py   outline of the property in a plan against the parcels
│   ├── plan_context.py surroundings in a plan against the orthophoto or the boundaries
│   ├── ocr.py          cadastral references printed in the listing's photos
│   ├── landcover.py    CORINE land cover (calibration)
│   ├── shapes.py       polygon geometry (calibration)
│   └── cache.py        disk cache
└── sources/
    ├── manual.py       CSV input
    └── boe.py          land auctions published in the BOE
webapp/                 static web map + optional local server
examples/               sample, demo and template CSVs
docs/                   methodology (EN/ES), calibration, agent, benchmark and product vision
tests/                  over 2,900 tests, no network
.mcp.json               the MCP server for Claude Code (manual mode)
.claude/commands/       /verificar-ubicacion (manual mode)
```

## Development

```bash
pip install -e ".[dev]"
pytest              # tests (external APIs are simulated)
ruff check .        # lint
ruff format .       # format
```

Optional extras: `pip install -e ".[ocr]"` to read the cadastral references
printed in listing photos (it also needs the
[Tesseract](https://github.com/tesseract-ocr/tesseract) program; if it is
missing, a warning says so and the photos are not read) and
`pip install -e ".[agente]"` for the location verifier's MCP server (Python
3.11+). The verifier also needs
[Claude Code](https://code.claude.com/) installed and logged in with your
subscription; no API key is used.

## Limitations

This is a screening tool. It does not replace a geotechnical study, an
environmental assessment, an urban-planning report or a grid access request.
Distance to a substation says nothing about available capacity, flood risk is
read at one point and nobody has studied it on most land, and official grid data
only covers Andalusia. More in
[docs/METHODOLOGY.md](docs/METHODOLOGY.md#limitations). Where the project could
go next: [docs/VISION.md](docs/VISION.md).

## Calibration

The weights are expert judgement, so they were tested against the 454 solar
plants already built in Andalusia and 454 random rustic points in the same
provinces. The engine ranks a real plant above a random point 87 % of the time
(AUC 0.87), or 81 % without the substations that may have been built for those
plants and the power lines that reach them. On 108 official plants it had never
seen, 82 %. Weights fitted on seven provinces do not beat the expert ones on the
eighth, so the expert weights stay.

Two rules did not hold up and have changed:

- **Flood risk** was guessed from nearby rivers, which told nothing apart. It now
  comes from the official flood maps, and land nobody has studied does not score.
- **The discard beyond 10 km from a substation** threw out 27 of the real plants.
  A power line within 5 km now spares a parcel, which brings back 16 of them.
  Checked once on 118 official plants set aside for that, it holds: 9 of the 12 it
  threw out come back.

Full write-up: [docs/CALIBRATION.md](docs/CALIBRATION.md).

## Data sources and attribution

| Source | Used for | Terms |
|---|---|---|
| [Agencia Andaluza de la Energía](https://www.agenciaandaluzadelaenergia.es/MapMiea/) (WFS) | Substations, power lines and solar plants (calibration) | Free reuse crediting the Agency |
| [EEA Natura 2000](https://natura2000.eea.europa.eu/) | Protected areas | EEA reuse policy |
| [REDIAM](https://portalrediam.cica.es/geonetwork/srv/api/records/6608ad36-f7a0-4b93-916f-ceb875459e57) (Junta de Andalucía) | Natura 2000 in Andalusia when the EEA does not answer; livestock routes; calibration | Free use crediting authors and owners |
| [SNCZI](https://www.miteco.gob.es/es/agua/temas/gestion-de-los-riesgos-de-inundacion/snczi.html) (Ministerio para la Transición Ecológica y el Reto Demográfico), served by the IGN | Official flood zones | Free use crediting the Ministry as author and owner |
| [PVGIS](https://joint-research-centre.ec.europa.eu/pvgis-online-tool_en) (European Commission, JRC) | Solar yield | Free public API |
| [Open-Meteo](https://open-meteo.com/) | Elevation (slope) | CC BY 4.0 |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) (Overpass, Nominatim) | Rivers, towns, livestock routes, geocoding; solar plants (calibration) | ODbL |
| [e-Distribución](https://www.edistribucion.com/es/red-electrica/nodos-capacidad-red/capacidad-generacion.html) | Free generation capacity by substation | Free download for own use; its legal notice does not allow republishing the file, so it is not in this repository |
| [Catastro](https://www.sedecatastro.gob.es/) (OVC web services) | Real parcel location; rustic/urban class | Free public service |
| [CORINE Land Cover 2018](https://land.copernicus.eu/en/products/corine-land-cover) (Copernicus, EEA) | Land cover of the calibration points | Free reuse crediting © European Union, Copernicus Land Monitoring Service |
| [IGN / CNIG](https://www.scne.es/) | Basemaps of the web map; PNOA orthophoto to check a listing's screenshots | CC BY 4.0 |
| [Portal de Subastas del BOE](https://subastas.boe.es/) | Land auctions | Public information |

The agent identifies itself with a User-Agent, caches every response and
pauses between requests to respect the usage policies of these public services.

## License

[MIT](LICENSE) © 2026 Alberto Latorre Moreno
