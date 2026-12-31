# Webapp — Solar Land Scout · Andalucía

Static web app (no backend, no build step) that shows on a map of Andalusia:

- The **official Andalusian power grid**: 400/220/132/66/50 kV lines and ~480
  substations from the WFS of the *Agencia Andaluza de la Energía* (the service
  behind its [MapMiea](https://www.agenciaandaluzadelaenergia.es/MapMiea/) viewer).
- The **parcels evaluated by the agent**, coloured by verdict, with the score
  inside the marker. Parcels that share a point, or overlap at the current zoom, are
  spread out with a line to their real point, so all of them can be seen and clicked.
  Those that could not be analysed are shown in grey.
- The **Localizador** tab: how a listing is matched with its parcel, on an invented
  town ([`build_locator_demo.py`](build_locator_demo.py)); the decisions come from the
  real engine.
- A **list view** with search, filters (verdict, municipality, location, origin, minimum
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
| `data/locator.js` | Invented example of the Localizador tab, decided by the real engine | ✅ |
| `data/properties.local.js` | Your own results; preferred over the demo when present | ❌ ignored |
| `data/geo_overrides.json` | Locations refined with the 🛰 button | ❌ ignored |
| `data/*_raw.json` | Raw WFS downloads used to build `grid.js` | ❌ ignored |

Regenerate them with [`build_data.py`](build_data.py):

```bash
python webapp/build_data.py                                  # public demo
python webapp/build_locator_demo.py                          # Localizador tab (no network)
python webapp/build_data.py --results "output/results*.json"  # your data → properties.local.js
python webapp/build_data.py --download-grid                  # refresh the grid from the WFS
```

Your own results always go to `properties.local.js`, which is git-ignored, so
they cannot end up in the public repository by accident (a test also checks
that `properties.js` only contains demo parcels).

## Location verification (local server only)

Markers are **hollow** when the location is approximate (the verdict is
provisional) and **filled** when it is exact or verified; N1/N2 badges mark the
candidates for verification. Each parcel with an approximate location shows a
**🛰 Verificar ubicación** button that runs the same flow as
`solar-agent --verificar` ([docs/AGENTS.md](../docs/AGENTS.md)): the evidence
card (the text and photos against every parcel of the municipality), the free
cascade (cadastral reference or polygon/parcel from the listing), then the
location verifier (Claude Code on your subscription, with the
project's MCP tools), then the deterministic check. If the parcel is
verified, it is **re-evaluated with the same engine as the CLI**, the card shows
the agent's evidence and the cadastral reference, and the result is stored in
`data/geo_overrides.json`. If not, the card says why and the verdict stays
provisional. When several parcels are possible the location is **ambiguous**: the
card lists the best three, in order and with their evidence, **Ver en el mapa**
shows them as numbered pins, and **Es esta** picks one by hand, which is checked
in the Catastro and re-scored like any other.

Pass the CSV that contains the listing texts and photos:

```bash
python webapp/server.py --csv my_parcels.csv              # --sin-agente: evidence card and cascade only
```

## Deep links

`?view=list` opens the list, `?view=locator` the Localizador tab, `?sel=<id>` opens a parcel; they can be combined:
`?view=list&sel=demo-01`.
