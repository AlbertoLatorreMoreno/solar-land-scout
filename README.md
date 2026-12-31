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
produce. Solar Land Scout does that first pass automatically. For each parcel
it queries seven official and open data sources, scores seven criteria and
returns a **0–100 score** with a verdict, **VIABLE / REVISAR / DESCARTAR**
(viable / review / discard), explained criterion by criterion.

## Highlights

- **Official data, not guesses.** Substations and power lines from the WFS of
  the Andalusian Energy Agency, Natura 2000 sites from the European Environment
  Agency (or the Andalusian government when it does not answer), flood zones from
  the Spanish government's maps, solar yield from PVGIS (European Commission),
  parcels from the Spanish Catastro.
- **An agent where rules run out: the location verifier.** Listings rarely say
  which cadastral parcel they sell. For the most promising candidates, Claude
  Code — on the user's own subscription, no paid API — matches the places in the
  listing with the Catastro's official names through a local MCP server. It gives
  clues with a literal quote; code checks them, weighs all the evidence and
  decides. The scoring itself stays deterministic, on purpose
  ([design](docs/AGENTS.md)).
- **Honest about uncertainty.** Every coordinate carries its precision. With an
  approximate location, the criteria that depend on the point score and warn
  but never discard: the verdict is *provisional* until the real parcel is
  found. A parcel can only be VIABLE if every data source answered, and what
  nobody has studied (flood risk, on most land) does not score: a note says so.
- **Measured, not claimed.** The verifier competes with the free deterministic
  cascade on [real land auctions](docs/BENCHMARK.md) whose official cadastral
  reference is the hidden answer: parcels found, wrong parcels, turns, tokens,
  time and notional cost. The scoring is tested against the
  [454 solar plants already built](docs/CALIBRATION.md) in Andalusia.
- **Resilient to flaky public APIs.** Disk cache, retries, Overpass mirror
  rotation that demotes failing instances (including broken mirrors that answer
  HTTP 200 with an error page), and fallbacks from official sources to OSM.
- **Tested without the network.** 2689 tests with simulated APIs and a stand-in
  for Claude Code, CI on Python 3.10–3.13, linted and formatted with ruff.
- **Privacy by design.** Owners' names and ID numbers in registry texts are
  removed by a rule-based redactor before anything is stored or shown to the
  agent (a heuristic, tested on the formats found in BOE auctions, including
  unpunctuated upper-case boundaries; it reduces exposure but cannot promise
  100 %); the repository only
  ships fictitious demo parcels and aggregate benchmark results, and a test
  fails if real listings ever reach the published demo.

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
    end
    AG --> GRID & NAT & PV & DEM & OSM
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
   *ambiguous*, with the best three on the map to choose by hand.

The same tools are available by hand: open Claude Code in the repository and
type `/verificar-ubicacion <listing>`. The web map's local server runs the
verifier from a **Verify location** button. [How it is built](docs/AGENTS.md) ·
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
**Evidence card + clue agent** (75 development lots, cross-validated): 13
parcels accepted, none wrong, 12 of them cited in the text; in 13 more lots the
right parcel is one of the three proposed. The clue agent accounts for 1 of
those 13: on registry texts it adds little ([details](docs/BENCHMARK.md)).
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
    18.0 ha · 162,000 € · ~9.0 MW  (37.0350, -4.6200)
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
with the evaluated parcels. It has a list view with filters and CSV export, a
detail panel with the seven criteria, deep links and an orthophoto basemap.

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
tests/                  2689 tests, no network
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
