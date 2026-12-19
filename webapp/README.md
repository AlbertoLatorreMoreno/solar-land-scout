# Webapp — Solar Land Scout · Andalucía

Static web app (no backend, no build step) that shows on a map of Andalusia:

- The **official Andalusian power grid**: 400/220/132/66/50 kV lines and ~480
  substations from the WFS of the *Agencia Andaluza de la Energía* (the service
  behind its [MapMiea](https://www.agenciaandaluzadelaenergia.es/MapMiea/) viewer).
- The **parcels evaluated by the agent**, coloured by verdict, with the score
  inside the marker.
- A **list view** with search, filters (verdict, municipality, origin, minimum
  score, max price, €/m², min surface, max grid distance), sorting, a
  "weakest criterion" column and **CSV export** of the filtered rows.
- A **detail panel** with the seven criteria, warnings, deep link (`?sel=<id>`)
  and a print layout (Ctrl+P prints only the open parcel).
- Two basemaps from the Spanish National Geographic Institute (IGN, CC BY 4.0,
  no API key): a muted topographic map and the **PNOA orthophoto** to see the
  real terrain.

Filters are stored in the URL, so a filtered view can be shared.

## Run it

```bash
python webapp/server.py          # http://localhost:8123 (recommended)
```

or just open `webapp/index.html` with a double click (everything works except
the location-refinement button, which needs the local server).

## Data files

| File | Content | In git? |
|---|---|---|
| `data/grid.js` | Compact power grid (lines + substations) | ✅ |
| `data/properties.js` | **Public demo**: fictitious parcels scored with real data | ✅ |
| `data/properties.local.js` | Your own results; preferred over the demo when present | ❌ ignored |
| `data/geo_overrides.json` | Locations refined with the 🛰 button | ❌ ignored |
| `data/*_raw.json` | Raw WFS downloads used to build `grid.js` | ❌ ignored |

Regenerate them with [`build_data.py`](build_data.py):

```bash
python webapp/build_data.py                                  # public demo
python webapp/build_data.py --results "output/results*.json"  # your data → properties.local.js
python webapp/build_data.py --download-grid                  # refresh the grid from the WFS
```

Your own results always go to `properties.local.js`, which is git-ignored, so
they cannot end up in the public repository by accident (a test also checks
that `properties.js` only contains demo parcels).

## Location refinement (local server only)

Each parcel with an approximate location shows a **🛰 Afinar ubicación** button.
The server looks for the real parcel through the Catastro (cadastral reference
or polygon/parcel from the listing text, plus local OCR of the photos) and,
failing that, through the place name in the title. If it finds a better point,
it **re-evaluates the parcel with the same engine as the CLI** and stores the
result in `data/geo_overrides.json`.

Pass the CSV that contains the listing texts so the Catastro can be queried:

```bash
python webapp/server.py --csv my_parcels.csv
```

## Deep links

`?view=list` opens the list, `?sel=<id>` opens a parcel; they can be combined:
`?view=list&sel=demo-01`.
