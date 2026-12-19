# Changelog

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
  - 87 tests without network access;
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
