"""Snapshots and diffs: pure functions, unit tested.

A snapshot keeps, for each feature near a watch area, its id, name, a few
attributes, its size and a fingerprint of its geometry. Geometry itself is
never stored, so licence terms that forbid redistribution are respected and
the repository stays small.
"""

from __future__ import annotations

import hashlib
import math

import shapely

ROUND_M = 1.0  # geometry fingerprint tolerance, metres


def fingerprint(geom) -> str:
    """Hash of a geometry snapped to a 1 m grid (in a metric CRS)."""
    g = shapely.set_precision(shapely.normalize(geom), ROUND_M)
    return hashlib.sha1(shapely.to_wkb(g, hex=False)).hexdigest()[:16]


def size(geom) -> tuple[str, float]:
    if geom.geom_type in ("Polygon", "MultiPolygon"):
        return "ha", round(geom.area / 1e4, 2)
    if geom.geom_type in ("LineString", "MultiLineString"):
        return "km", round(geom.length / 1e3, 3)
    return "pt", 0.0


def clean(v):
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    if hasattr(v, "item"):  # numpy scalar
        v = v.item()
    return v if isinstance(v, (int, float, bool)) else str(v)


def build(gdf, areas, id_col, name_col, attr_cols, buffer_m):
    """Snapshot of the features in gdf near the watch areas.

    gdf and areas are GeoDataFrames in the same metric CRS. areas must have
    columns 'area_id' and 'geometry'.
    """
    zones = [(a.area_id, a.geometry.buffer(buffer_m)) for a in areas.itertuples()]
    tree = shapely.STRtree([z for _, z in zones])
    out = {}
    for row in gdf.itertuples(index=False):
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        hit = tree.query(geom, predicate="intersects")
        if len(hit) == 0:
            continue
        fid = str(clean(getattr(row, id_col)))
        unit, value = size(geom)
        rec = {
            "name": clean(getattr(row, name_col)) if name_col else None,
            "attrs": {c: clean(getattr(row, c)) for c in attr_cols},
            "size": value,
            "unit": unit,
            "geom": fingerprint(geom),
            "areas": sorted(zones[i][0] for i in hit),
        }
        if fid in out:  # multipart split over rows: merge areas, keep both prints
            prev = out[fid]
            prev["areas"] = sorted(set(prev["areas"]) | set(rec["areas"]))
            prev["geom"] = hashlib.sha1((prev["geom"] + rec["geom"]).encode()).hexdigest()[:16]
            prev["size"] = round(prev["size"] + rec["size"], 3)
        else:
            out[fid] = rec
    return out


def diff(old: dict, new: dict) -> list[dict]:
    """Changes between two snapshots, each tagged with the watch areas it touches."""
    changes = []
    for fid in sorted(set(new) - set(old)):
        n = new[fid]
        changes.append(dict(kind="added", id=fid, name=n["name"], areas=n["areas"],
                            detail=f"{n['size']} {n['unit']}"))
    for fid in sorted(set(old) - set(new)):
        o = old[fid]
        changes.append(dict(kind="removed", id=fid, name=o["name"], areas=o["areas"],
                            detail="no longer present near the watch areas"))
    for fid in sorted(set(old) & set(new)):
        o, n = old[fid], new[fid]
        areas = sorted(set(o["areas"]) | set(n["areas"]))
        attr_changes = [
            f"{k}: {o['attrs'].get(k)!r} -> {n['attrs'].get(k)!r}"
            for k in sorted(set(o["attrs"]) | set(n["attrs"]))
            if o["attrs"].get(k) != n["attrs"].get(k)
        ]
        if attr_changes:
            changes.append(dict(kind="attributes", id=fid, name=n["name"], areas=areas,
                                detail="; ".join(attr_changes)))
        if o["geom"] != n["geom"]:
            changes.append(dict(kind="boundary", id=fid, name=n["name"], areas=areas,
                                detail=f"{o['size']} -> {n['size']} {n['unit']}"))
        if o["areas"] != n["areas"]:
            changes.append(dict(kind="areas", id=fid, name=n["name"], areas=areas,
                                detail=f"{', '.join(o['areas'])} -> {', '.join(n['areas'])}"))
    return changes


def by_area(changes: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for c in changes:
        for a in c["areas"]:
            out.setdefault(a, []).append(c)
    return dict(sorted(out.items()))
