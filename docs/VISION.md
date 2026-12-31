# Product vision

Solar Land Scout started as a personal tool to screen cheap rustic land near
Málaga for solar plants. This page sketches how it could grow into a product.

## The problem

Whoever originates a solar project spends weeks screening land. Listing
portals show price and size, but nothing about slope, grid distance or
environmental protection; professional GIS tools score theoretical parcels, not
the plots that are actually for sale.

## The idea

Cross **real land-for-sale deal flow** with a **technical score built on
official open data**, at a price that small developers, rural land agencies and
landowners can afford.

## Roadmap

| Priority | Feature |
|---|---|
| Must | PDF report per parcel, the document a developer takes to an investment committee |
| Must | Email alerts when a new parcel scores above a threshold |
| Must | Side-by-side comparison of 2–4 parcels (the data is already in each result) |
| Should | **Grid capacity layer** from the operators' official capacity maps: the biggest differentiator (today, only a note with e-Distribución's file) |
| Should | Draw a polygon on the map and analyse the whole area on demand |
| Should | Official flood zones (SNCZI) over the whole parcel instead of one point, and the agricultural layer (SIGPAC) |
| Should | Price history per listing (a falling price signals a motivated seller) |
| Could | Portfolio mode (total MW, land capex) and white-label for agencies |
| Won't, for now | Full financial modelling (LCOE, IRR): that belongs to the consultancy phase |

## How the architecture would evolve

The scoring engine (`scoring.py`) and every module in `geo/` are already
independent of the CLI, so they can be reused unchanged behind an API:

- **FastAPI** endpoints instead of the CLI, with a task queue for analyses that
  call slow public APIs.
- **PostgreSQL + PostGIS** for parcels, results and spatial queries; vector
  tiles for the heavy grid layers.
- The disk cache (`geo/cache.py`) moves to Redis behind the same two functions.
- Weights and thresholds become a **scoring profile per organisation**, stored
  as data: different investors weigh risk differently.

## Main risks

1. **Listing data.** Commercial portals restrict automated extraction. The
   sustainable routes are public sources (court and tax auctions published in
   the BOE), licensed data feeds, or tools where users clip listings from their
   own browser session.
2. **Distance is not capacity, and capacity is not a permit.** Grid queues and
   access procedures change constantly, so the score must be sold as
   probabilistic screening, never as a verdict on connection.
3. **Free public APIs.** They have rate limits and outages; aggressive caching
   is already in place, and self-hosting PVGIS-like data or an Overpass mirror
   is the next step at scale.
