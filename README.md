# DATA-WATCH ZA

Scheduled checks of the open data behind renewable energy site screening in
South Africa. Once a month, a GitHub Action looks for new releases of
protected areas, power infrastructure, environmental applications and grid
capacity, compares what lies in and around each watched site with the last
run, and opens an issue listing what changed, site by site.

It is the maintenance half of [SITE-SCREEN ZA](https://github.com/seabilwe/site-screen-za).
A screening result is only as current as its data. A new nature reserve, a
competing EIA application or a new grid capacity assessment can change a site's
status, and this watch catches those changes without anyone opening a portal.

## What is watched

| Source | Publisher | Released | How it is checked |
|---|---|---|---|
| Protected areas (WDPA, South Africa) | UNEP-WCMC & IUCN, Protected Planet | monthly | Downloads the country file; compares every protected area near a site by ID, status, designation, IUCN category and boundary |
| Power lines and substations | OpenStreetMap, via the Overpass API | continuously | Queries the sites' surroundings; compares each line and substation by ID, voltage, operator and geometry |
| Renewable energy EIA applications (REEA) | DFFE, listed in SANSA's SAEOSS catalogue | quarterly | Reads the catalogue API and reports a new quarterly release. The data download needs a free DFFE login, so it is flagged, not fetched |
| Generation Connection Capacity Assessment (GCCA) | NTCSA | yearly, with updates | Reads the GCCA page and reports new or removed documents |

A source that cannot be reached is reported as "could not check" and the
others still run.

## How a change is found

For each source, features within `buffer_km` (default 5 km) of a watched
site are reduced to a small record: ID, name, the attributes that matter, size
(ha or km) and a fingerprint of the geometry, snapped to 1 m in an equal-area
projection. The next run builds the same records and compares them:

| Change | Meaning |
|---|---|
| New | a feature appears near a site, e.g. a newly declared reserve |
| Gone | a feature near a site is no longer listed |
| Details changed | an attribute changed, e.g. status Proposed → Designated, a line uprated |
| Boundary changed | the geometry moved by more than about a metre |
| Now touches different sites | the feature's reach changed |

Geometry itself is never stored, only fingerprints. WDPA's terms forbid
redistribution, so the repository holds no copy of any dataset, and its state
stays a few kilobytes.

## Run it

**On GitHub:** Actions → *Data watch* → *Run workflow*. Scheduled runs happen
on the 2nd of each month. Each run commits `state/` and a dated report in
`reports/`, and opens an issue labelled `data-change` when anything near a
site changes. GitHub emails issue notifications, so changes arrive in your inbox.

**Locally:**

```bash
pip install -r requirements.txt
python -m datawatch              # all sources
python -m datawatch --only gcca  # one source
python -m pytest -q              # offline tests, no network needed
```

The first run records a baseline. It reports changes starting with the second run.

## Watch your own sites

Put polygons in `areas/` and list them in `watch.yaml`:

```yaml
areas:
  - file: areas/my_sites.geojson
    id_field: site_id
    name_field: name
buffer_km: 5
```

The three demo sites are hypothetical boundaries in the Northern Cape, the
same ones SITE-SCREEN ZA screens.

## Layout

```
watch.yaml            areas, buffer and sources
datawatch/sources.py  one fetcher and parser per source
datawatch/snapshot.py records, fingerprints and the diff
datawatch/report.py   Markdown report, grouped by site
datawatch/cli.py      the run: fetch, compare, save state, report
.github/workflows/    monthly watch and tests on every push
```

## Limits

* Download links follow each publisher's current pattern. If a publisher
  changes its site, that source reports "could not check" until the
  fetcher is updated. It does not fail silently.
* REEA and GCCA are watched for new releases, not compared feature by
  feature, because the REEA download needs a login and GCCA is published
  as documents.
* OpenStreetMap is edited by volunteers. A change there is a prompt to look,
  not proof that something was built.

## How to cite

If you use this work in a report, paper, presentation or another tool, please cite it:

> Tilodi, S.P.L. (2026). *DATA-WATCH ZA: monitoring of renewable energy site data* (Version 0.1.0) [Computer software]. https://github.com/seabilwe/data-watch-za

GitHub's **Cite this repository** button (from `CITATION.cff`) gives the same citation in APA and BibTeX. Keep the licence and copyright notice in any copy or adaptation. Maps and figures on [seabilwe.github.io](https://seabilwe.github.io) follow the [site's usage terms](https://seabilwe.github.io/license.html).

## Credits

Built by Seabilwe Tilodi. Data: UNEP-WCMC & IUCN Protected Planet (WDPA),
OpenStreetMap contributors (ODbL), DFFE REEA via SANSA SAEOSS, NTCSA GCCA.

Licence: MIT.
