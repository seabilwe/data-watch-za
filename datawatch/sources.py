"""Where each dataset is checked and how it is read.

Each source returns a Release: a label that changes when the publisher
releases something new, plus (for feature sources) a GeoDataFrame in WGS84
with an id column, a name column and the attributes worth comparing.
Parsing is split from downloading so the parsers can be tested offline.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import geopandas as gpd
import pandas as pd
import requests
from shapely.geometry import LineString, Point, Polygon

UA = {"User-Agent": "data-watch-za/0.1 (+https://github.com/seabilwe/data-watch-za)"}
TIMEOUT = 120


@dataclass
class Release:
    label: str
    url: str | None = None
    gdf: gpd.GeoDataFrame | None = None
    id_col: str = "id"
    name_col: str | None = "name"
    attr_cols: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)   # release-mode sources: what was published
    note: str = ""


def _get(url, **kw):
    r = requests.get(url, headers=UA, timeout=TIMEOUT, **kw)
    r.raise_for_status()
    return r


# -- WDPA -------------------------------------------------------------------

WDPA_URL = ("https://d1gam3xoknrgr2.cloudfront.net/current/"
            "WDPA_WDOECM_{mon}{year}_Public_ZAF_shp.zip")


def wdpa_candidates(today: dt.date, months: int = 3) -> list[tuple[str, str]]:
    """(label, url) for this month and the months before, newest first."""
    out = []
    y, m = today.year, today.month
    for _ in range(months):
        mon = dt.date(y, m, 1).strftime("%b")
        out.append((f"{mon}{y}", WDPA_URL.format(mon=mon, year=y)))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out


ID_FIELDS = ["SITE_PID", "WDPA_PID", "SITE_ID", "WDPAID"]
NAME_FIELDS = ["NAME_ENG", "NAME", "ORIG_NAME"]
WDPA_ATTRS = ["DESIG_ENG", "DESIG_TYPE", "IUCN_CAT", "STATUS", "STATUS_YR", "GOV_TYPE", "REP_AREA"]


def read_wdpa_zip(data: bytes) -> gpd.GeoDataFrame:
    """Read every polygon shapefile in a WDPA download (zips inside a zip)."""
    frames = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        def unpack(blob, into):
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                for name in z.namelist():
                    if name.endswith("/"):
                        continue
                    target = into / Path(name).name
                    if name.lower().endswith(".zip"):
                        sub = into / Path(name).stem
                        sub.mkdir(exist_ok=True)
                        unpack(z.read(name), sub)
                    else:
                        target.write_bytes(z.read(name))

        unpack(data, tmp)
        for shp in sorted(tmp.rglob("*.shp")):
            if "polygon" not in shp.name.lower():
                continue
            frames.append(gpd.read_file(shp))
    if not frames:
        raise ValueError("No polygon shapefile found in the WDPA download")
    gdf = pd.concat(frames, ignore_index=True)
    return gpd.GeoDataFrame(gdf, geometry="geometry", crs=frames[0].crs)


def normalise_wdpa(gdf) -> Release:
    idc = next((c for c in ID_FIELDS if c in gdf.columns), None)
    if idc is None:
        raise ValueError(f"No WDPA id column among {list(gdf.columns)}")
    namec = next((c for c in NAME_FIELDS if c in gdf.columns), None)
    attrs = [c for c in WDPA_ATTRS if c in gdf.columns]
    return Release(label="", gdf=gdf.to_crs(4326), id_col=idc, name_col=namec, attr_cols=attrs)


def wdpa(cfg, bbox, today=None) -> Release:
    today = today or dt.date.today()
    errors = []
    for label, url in wdpa_candidates(today):
        try:
            r = requests.head(url, headers=UA, timeout=30, allow_redirects=True)
            if r.status_code != 200:
                errors.append(f"{label}: HTTP {r.status_code}")
                continue
            rel = normalise_wdpa(read_wdpa_zip(_get(url).content))
            rel.label, rel.url = f"WDPA {label}", url
            return rel
        except requests.RequestException as e:
            errors.append(f"{label}: {e}")
    raise RuntimeError("No WDPA release found: " + "; ".join(errors))


# -- OpenStreetMap power infrastructure (Overpass) ---------------------------

OVERPASS = "https://overpass-api.de/api/interpreter"


def overpass_query(bbox) -> str:
    w, s, e, n = bbox
    b = f"{s},{w},{n},{e}"
    return (f"[out:json][timeout:180];("
            f'way["power"~"^(line|minor_line|cable)$"]({b});'
            f'way["power"="substation"]({b});'
            f'node["power"="substation"]({b});'
            f");out tags geom;")


def parse_overpass(payload: dict) -> gpd.GeoDataFrame:
    rows = []
    for el in payload.get("elements", []):
        tags = el.get("tags", {})
        if el["type"] == "node":
            geom = Point(el["lon"], el["lat"])
        elif el["type"] == "way" and el.get("geometry"):
            pts = [(p["lon"], p["lat"]) for p in el["geometry"]]
            closed = len(pts) >= 4 and pts[0] == pts[-1]
            if tags.get("power") == "substation" and closed:
                geom = Polygon(pts)
            elif len(pts) >= 2:
                geom = LineString(pts)
            else:
                continue
        else:
            continue
        rows.append({
            "id": f"{el['type']}/{el['id']}",
            "name": tags.get("name"),
            "power": tags.get("power"),
            "voltage": tags.get("voltage"),
            "operator": tags.get("operator"),
            "geometry": geom,
        })
    cols = ["id", "name", "power", "voltage", "operator", "geometry"]
    return gpd.GeoDataFrame(rows, columns=cols, geometry="geometry", crs=4326)


def osm_power(cfg, bbox, today=None) -> Release:
    r = requests.post(OVERPASS, data={"data": overpass_query(bbox)}, headers=UA, timeout=300)
    r.raise_for_status()
    payload = r.json()
    gdf = parse_overpass(payload)
    stamp = payload.get("osm3s", {}).get("timestamp_osm_base", dt.date.today().isoformat())
    return Release(label=f"OSM {stamp[:10]}", url=OVERPASS, gdf=gdf,
                   attr_cols=["power", "voltage", "operator"])


# -- DFFE REEA via the SAEOSS (SANSA) CKAN catalogue --------------------------

def parse_ckan(payload: dict) -> tuple[str, list[str]]:
    """Release label and file list from a CKAN package_show response."""
    res = payload["result"]
    files = []
    stamps = [res.get("metadata_modified") or ""]
    for r in res.get("resources", []):
        files.append(f"{r.get('name')} ({r.get('format') or '?'}): {r.get('url')}")
        stamps.append(r.get("last_modified") or r.get("created") or "")
    quarters = re.findall(r"(20\d\d)[\s_\-]*(?:Quarter\s*|Q)([1-4])", json.dumps(res), flags=re.I)
    if quarters:
        y, q = max((int(y), int(q)) for y, q in quarters)
        label = f"REEA {y} Q{q}"
    else:
        label = f"REEA catalogue {max(stamps)[:10]}"
    return label, sorted(files)


REEA_TITLE = re.compile(r"renewable energy eia application", re.I)


def pick_package(search_payload: dict) -> dict:
    """The REEA dataset from a CKAN package_search response."""
    for pkg in search_payload["result"]["results"]:
        if REEA_TITLE.search(pkg.get("title") or "") or REEA_TITLE.search(pkg.get("name", "").replace("_", " ")):
            return {"result": pkg}
    raise RuntimeError("REEA dataset not found in the catalogue search")


def reea(cfg, bbox, today=None) -> Release:
    """Ask the catalogue for the dataset by name; fall back to a search."""
    errors = []
    try:
        payload = _get(cfg["catalogue"]).json()
    except requests.RequestException as e:
        errors.append(f"package_show: {e}")
        base = cfg["catalogue"].split("/api/")[0]
        url = f"{base}/api/3/action/package_search"
        try:
            payload = pick_package(_get(url, params={"q": "Renewable Energy EIA Application", "rows": 20}).json())
        except (requests.RequestException, RuntimeError, KeyError) as e2:
            errors.append(f"package_search: {e2}")
            raise RuntimeError("; ".join(errors))
    label, files = parse_ckan(payload)
    return Release(label=label, url=cfg["catalogue"], files=files,
                   note="Download from https://egis.environment.gov.za (free registration).")


# -- NTCSA GCCA page -----------------------------------------------------------

class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)


DOC = re.compile(r"\.(pdf|xlsx?|zip|kmz|kml|csv)$", re.I)


def parse_gcca_page(html: str, base: str) -> tuple[str, list[str]]:
    p = _Links()
    p.feed(html)
    files = sorted({urljoin(base, h) for h in p.links
                    if DOC.search(h.split("?")[0]) and "gcca" in h.lower()})
    years = [int(y) for f in files for y in re.findall(r"GCCA[_\- ]?(20\d\d)", f, re.I)]
    digest = hashlib.sha1("\n".join(files).encode()).hexdigest()[:8]
    label = f"GCCA {max(years)} ({len(files)} files, {digest})" if years else f"GCCA page {digest}"
    return label, files


def gcca(cfg, bbox, today=None) -> Release:
    label, files = parse_gcca_page(_get(cfg["page"]).text, cfg["page"])
    if not files:
        raise RuntimeError("No GCCA documents found on the page; its layout may have changed")
    return Release(label=label, url=cfg["page"], files=files)


FETCHERS = {"wdpa": wdpa, "osm_power": osm_power, "reea": reea, "gcca": gcca}
