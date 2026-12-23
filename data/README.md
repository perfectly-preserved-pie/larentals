# Data artifacts

Application data is intentionally outside `assets/`: Dash serves that directory
to browsers, while the files here are private runtime inputs and pipeline outputs.

```text
data/
├── runtime/     # Mutable application state (the SQLite listing database)
├── sources/     # Downloaded or maintained upstream/reference inputs
├── derived/     # Reproducible application-ready layers and lookups
├── cache/       # Rebuildable geocoding caches
└── checkpoints/ # Temporary paid-work recovery state for listing pipelines
```

This file documents the upstream sources and builders for the artifacts below.

## Artifact locations

| Category | Location |
| --- | --- |
| Live listings database | `runtime/larentals.db` |
| Upstream broadband, education, and geography inputs | `sources/<domain>/` |
| Browser-independent map layers | `derived/layers/` |
| Derived property lookup snapshots | `derived/lookups/` |
| Rebuildable geocoding state | `cache/` |
| Temporary listing-pipeline checkpoints | `checkpoints/` |

## Farmers Markets

https://data.lacounty.gov/datasets/lacounty::farmers-markets/about

The map snapshot uses the county's [Farmers Markets GIS layer](https://public.gis.lacounty.gov/public/rest/services/LACounty_Dynamic/LMS_Data_Public/MapServer/40), queried as WGS 84 GeoJSON.

## LA City Rent Stabilization Ordinance (RSO) lookup

Preferred local artifact:

- `rso_property_lookup.json.gz`
- Built from LAHD's public RSO dashboard with `uv run build-rso-property-lookup`
- Matches rental listings by normalized property address and provides the LAHD
  RSO-unit count plus the Assessor unit-count range
- A result is displayed as **all units covered** only when the published RSO
  count covers the full range; otherwise the popup says to verify the listed
  unit. The public inventory does not identify which individual units are RSO.

## Schools

https://lab.data.ca.gov/dataset/california-public-schools-2025-26

Preferred local artifacts:

- `california_public_schools_2025_26.gpkg`
- `schools_socal.geojson`
- Build both with `uv run build-school-layer-geojson`
- Source of truth is the official California Open Data GeoPackage download
- Final GeoJSON is clipped to Southern California and reduced to the fields used by the map layer and popup
- Listing schools and districts are refreshed with `uv run enrich-schools` using the same school GeoPackage and the [2025–26 school district boundaries](https://lab.data.ca.gov/dataset/california-school-district-areas-2025-26).

## Breakfast Burritos

https://labreakfastburrito.com/
https://docs.google.com/spreadsheets/d/e/2PACX-1vRtLslbRsQydGCHn7TxcPZl1682DkrpdXXRgARONtraYuxUrzII6y3Y_pviMvxjDzeryCty8WXhiQwn/pubhtml?gid=0&single=true

Derived GeoJSON:

- `breakfast_burritos.geojson`
- Built from the published LABreakfastBurrito rankings spreadsheet
- Uses spreadsheet `LatLong` values when present
- Falls back to coordinates embedded in the linked Google Maps place URLs

## Oil & Gas Wells

https://egis-lacounty.hub.arcgis.com/datasets/lacounty::oil-and-gas-wells/about

The map uses the county's [Oil Gas Wells LA County GIS layer](https://services.arcgis.com/RmCCgQtiZLDCtblq/ArcGIS/rest/services/Oil_Gas_Wells_LA_County/FeatureServer/0), queried as WGS 84 GeoJSON in pages. Check the full feature count before replacing the snapshot.

## CPUC Broadband Availability

https://www.cpuc.ca.gov/industries-and-topics/internet-and-phone/broadband-mapping-program/broadband-availability

Preferred local artifact:

- `ca_broadband_geopackage.gpkg`
- Built from CPUC fixed consumer broadband deployment data with `uv run fetch-cpuc-broadband-geopackage`
- The fetch command writes `ca_broadband_geopackage.gpkg.metadata.json` and reuses the existing GeoPackage when CPUC's ETag, Last-Modified, and Content-Length source validators have not changed
- Force a rebuild with `uv run fetch-cpuc-broadband-geopackage --force`

## ALPR Cameras

https://maps.deflock.org/
https://dontgetflocked.com/
https://data.dontgetflocked.com/cameras.geojson.gz
https://www.openstreetmap.org/copyright

Preferred local artifact:

- `alpr_cameras.geojson.gz`
- Built from the live DeFlock/FlockHopper GeoJSON ALPR camera endpoint with `uv run fetch-alpr-cameras`
- Source records are derived from OpenStreetMap/Overpass `man_made=surveillance` + `surveillance:type=ALPR` features
- The local artifact is filtered to Southern California bounds used by the app map overlays
- The layer includes all ALPR brands/operators in the source feed, not only Flock-branded cameras
- The fetch command writes `alpr_cameras.geojson.gz.metadata.json` and reuses the existing artifact when source validators and bounds have not changed
- Force a rebuild with `uv run fetch-alpr-cameras --force`

## Supermarkets & Grocery Stores

https://data.lacity.org/Administration-Finance/Listing-of-Active-Businesses/6rrh-rzua/about_data
https://data.santamonica.gov/dataset/active-business-licenses/resource/484fe63d-a388-43fa-9714-8601254afcf0

Derived GeoJSON:

- `supermarkets_and_grocery_stores.geojson`
- The current snapshot uses the December 16, 2026 revision of LA's active businesses dataset.
- To rebuild, pass a city CSV export to `uv run build-supermarkets-geojson --input /path/to/export.csv`. For a filtered Socrata API export, use the city's display column names in the header (for example, `LOCATION` for `location_1` and `LOCATION ACCOUNT #` for `location_account`).
- Merged with Santa Monica active business licenses where `business_type = Grocery, Food Products`
- Santa Monica addresses are geocoded at build time with cached Nominatim lookups
- Filtered to NAICS `445100` and `445110`
- Excludes gas-station-branded businesses based on name matching

## Service Area ZIP/ZCTA Boundaries

https://gis.data.chhs.ca.gov/datasets/4b1e19484fd64b438f072eff8bdf6c5a_11/about
https://www.census.gov/programs-surveys/geography/guidance/geo-areas/zctas.html
https://gis.data.ca.gov/datasets/ca-zip-code-boundaries/about

Preferred local derived artifact:

- `socal_service_area_zip_codes.geojson`
- Built primarily from California Census ZIP Code Tabulation Areas
- Backfills California ZIPs missing from Census ZCTAs with CA Zip Code Boundaries
- Filtered to normalized ZIP codes currently present in `larentals.db` tables `buy` and `lease`
- Keeps only the `ZIPCODE` property used by the location filter callbacks
- Refresh locally with `uv run build-service-area-zip-geojson`
- The source polygons are Census ZCTAs, which approximate USPS ZIP Code areas for mapping; the client-side ZIP-code fallback still handles listings whose ZIP is present in the DB but missing from ZCTA polygons

## Parking Tickets Heatmap Layer

Inspired by the LA Controller's parking citation map:
https://parkingtickets.lacontroller.app/

https://data.lacity.org/Transportation/Parking-Citations/4f5p-udkv/about_data

Preferred local derived artifact:

- `parking_tickets_heatmap_2025.json.gz`
- Built from the fixed calendar-year window `2025-01-01` through `2025-12-31`
- Stores the top `50,000` grouped ticketed spots used for the heat surface
- Also stores the top `8,000` grouped hotspot markers used for close-up popups
- Refresh locally with `uv run build-parking-tickets-heatmap`
- Preferred API: Socrata v3 query endpoint for view `4f5p-udkv`
- Set `SOCRATA_APP_TOKEN` in `.env` or the environment to enable faster offline v3 requests
- Filters out zero/out-of-bounds coordinates before grouping
- Excludes rows with missing coordinates, implausible bounds, or invalid fine amounts
- Groups citations into rounded hotspot coordinates for weighted heatmap rendering
- Keeps up to the top `50,000` 2025 hotspots, similar to the LA Controller reference map

## LAHD complete property records

- `derived/lookups/lahd_records.json.gz` contains **all raw rows** from LAHD's
  [investigation/enforcement](https://data.lacity.org/d/eagk-wq48) and
  [violation](https://data.lacity.org/d/cr8f-uc4j) datasets. Both sources publish a
  quarterly update cadence.
- Popups and the records drawer read this same local snapshot. Visitors do not
  trigger per-property LAHD requests. The drawer shows the snapshot download date.
- Refresh manually with `uv run build-lahd-records-snapshot`, or use the
  **Refresh LAHD records snapshot** Actions workflow on the default branch.
- Actions checks on January 1, April 1, July 1, and October 1 at 10:17 UTC.
  A source `rowsUpdatedAt` change triggers a paginated full download of both
  datasets. Unchanged revisions leave the existing bytes and Git history alone.
- Downloads verify row counts and stable source revisions, then atomically
  replace the gzip artifact. Failed or partial downloads retain the old snapshot.
- The workflow commits changed data with its `contents: write` permission and
  calls the existing Docker build with the new commit SHA. This explicit call
  is necessary because a `GITHUB_TOKEN` commit does not trigger push workflows.
  Existing Docker credentials remain the only publishing secrets. Branch rules
  must permit the workflow bot to push snapshot updates.
- Docker's existing `COPY . /app` includes this committed artifact; it is outside
  `assets/` so browsers cannot download it through Dash's public asset directory.

### Los Angeles County assessor address index

`data/derived/lookups/assessor_addresses.zip` is the server-side address-to-AIN
index used in listing details. It contains only normalized site addresses,
units, ZIP codes, and parcel identifiers. The public app uses it locally and
does not serve the underlying assessor roll to visitors.

Download the [county assessor roll archive](https://apps.gis.lacounty.gov/static/hub/Assessor/Assessor_Parcel_Roll_2021_2025.zip)
and rebuild with `uv run python -m scripts.build_assessor_address_index /path/to/archive.zip`.
The builder uses the 2025 roll by default. Keep the source archive outside the
repository and publish the compact index with the app.
