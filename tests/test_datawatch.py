"""Offline tests: snapshots, diffs, parsers and a full run with fake sources."""

import datetime as dt
import io
import json
import shutil
import zipfile
from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Polygon, box

from datawatch import cli, snapshot, sources

ROOT = Path(__file__).resolve().parents[1]
CRS = "+proj=aea +lat_0=-29 +lon_0=21.5 +lat_1=-25.5 +lat_2=-31.5 +datum=WGS84 +units=m +no_defs"


def areas():
    return gpd.GeoDataFrame({"area_id": ["A", "B"]},
                            geometry=[box(0, 0, 1000, 1000), box(10_000, 0, 11_000, 1000)], crs=CRS)


def feats(rows):
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=CRS)


# -- snapshot / diff --------------------------------------------------------

def test_fingerprint_ignores_vertex_order_and_sub_metre_noise():
    p = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])
    q = Polygon([(100, 0), (100, 100), (0, 100), (0, 0)])
    assert snapshot.fingerprint(p) == snapshot.fingerprint(q)
    r = Polygon([(0, 0), (100.2, 0), (100.2, 100), (0, 100)])
    assert snapshot.fingerprint(p) == snapshot.fingerprint(r)
    s = Polygon([(0, 0), (105, 0), (105, 100), (0, 100)])
    assert snapshot.fingerprint(p) != snapshot.fingerprint(s)


def test_build_keeps_only_features_near_areas():
    g = feats([
        {"id": 1, "name": "in A", "st": "x", "geometry": box(100, 100, 200, 200)},
        {"id": 2, "name": "near B", "st": "x", "geometry": box(11_400, 0, 11_500, 100)},
        {"id": 3, "name": "far", "st": "x", "geometry": box(50_000, 0, 50_100, 100)},
    ])
    snap = snapshot.build(g, areas(), "id", "name", ["st"], buffer_m=500)
    assert set(snap) == {"1", "2"}
    assert snap["1"]["areas"] == ["A"] and snap["2"]["areas"] == ["B"]
    assert snap["1"]["size"] == 1.0 and snap["1"]["unit"] == "ha"


def test_build_lines_measured_in_km_and_touch_both_areas():
    g = feats([{"id": "way/9", "name": None, "st": None,
                "geometry": LineString([(500, 500), (10_500, 500)])}])
    snap = snapshot.build(g, areas(), "id", "name", ["st"], buffer_m=0)
    assert snap["way/9"]["unit"] == "km" and snap["way/9"]["size"] == 10.0
    assert snap["way/9"]["areas"] == ["A", "B"]


def test_diff_reports_every_kind_of_change():
    old_g = feats([
        {"id": 1, "name": "PA one", "st": "Designated", "geometry": box(100, 100, 200, 200)},
        {"id": 2, "name": "PA two", "st": "Designated", "geometry": box(300, 300, 400, 400)},
        {"id": 3, "name": "PA three", "st": "Designated", "geometry": box(500, 500, 600, 600)},
    ])
    new_g = feats([
        {"id": 1, "name": "PA one", "st": "Proposed", "geometry": box(100, 100, 200, 200)},
        {"id": 2, "name": "PA two", "st": "Designated", "geometry": box(300, 300, 450, 400)},
        {"id": 4, "name": "PA four", "st": "Designated", "geometry": box(10_100, 100, 10_200, 200)},
    ])
    old = snapshot.build(old_g, areas(), "id", "name", ["st"], 0)
    new = snapshot.build(new_g, areas(), "id", "name", ["st"], 0)
    ch = {(c["kind"], c["id"]) for c in snapshot.diff(old, new)}
    assert ch == {("added", "4"), ("removed", "3"), ("attributes", "1"), ("boundary", "2")}
    detail = next(c for c in snapshot.diff(old, new) if c["kind"] == "attributes")["detail"]
    assert "'Designated' -> 'Proposed'" in detail
    assert snapshot.diff(new, new) == []
    grouped = snapshot.by_area(snapshot.diff(old, new))
    assert set(grouped) == {"A", "B"} and len(grouped["B"]) == 1


def test_clean_handles_nan_and_numpy():
    import numpy as np
    assert snapshot.clean(float("nan")) is None
    assert snapshot.clean(np.int64(4)) == 4 and isinstance(snapshot.clean(np.int64(4)), int)


# -- parsers ------------------------------------------------------------------

def test_wdpa_candidates_roll_over_the_year():
    c = sources.wdpa_candidates(dt.date(2027, 1, 15))
    assert [label for label, _ in c] == ["Jan2027", "Dec2026", "Nov2026"]
    assert c[1][1].endswith("WDPA_WDOECM_Dec2026_Public_ZAF_shp.zip")


def test_read_wdpa_nested_zip(tmp_path):
    g = gpd.GeoDataFrame({"WDPAID": [11, 12], "NAME": ["Alpha", "Beta"],
                          "DESIG_ENG": ["Nature Reserve"] * 2, "STATUS": ["Designated"] * 2},
                         geometry=[box(20, -29, 20.1, -28.9), box(21, -29, 21.1, -28.9)], crs=4326)
    shp_dir = tmp_path / "inner"
    shp_dir.mkdir()
    g.to_file(shp_dir / "WDPA_WDOECM_Dec2026_Public_ZAF_shp-polygons.shp")
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        for f in shp_dir.iterdir():
            z.write(f, f.name)
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as z:
        z.writestr("WDPA_WDOECM_Dec2026_Public_ZAF_shp_0.zip", inner.getvalue())
        z.writestr("Summary.pdf", b"%PDF")
    rel = sources.normalise_wdpa(sources.read_wdpa_zip(outer.getvalue()))
    assert rel.id_col == "WDPAID" and rel.name_col == "NAME"
    assert set(rel.attr_cols) == {"DESIG_ENG", "STATUS"} and len(rel.gdf) == 2


def test_parse_overpass():
    payload = {"elements": [
        {"type": "node", "id": 1, "lat": -29.0, "lon": 21.0,
         "tags": {"power": "substation", "name": "Aries", "voltage": "400000"}},
        {"type": "way", "id": 2, "tags": {"power": "line", "voltage": "132000"},
         "geometry": [{"lat": -29.0, "lon": 21.0}, {"lat": -29.1, "lon": 21.1}]},
        {"type": "way", "id": 3, "tags": {"power": "substation"},
         "geometry": [{"lat": -29, "lon": 21}, {"lat": -29, "lon": 21.01},
                      {"lat": -29.01, "lon": 21.01}, {"lat": -29, "lon": 21}]},
        {"type": "relation", "id": 4, "tags": {"power": "substation"}},
    ]}
    g = sources.parse_overpass(payload)
    assert list(g["id"]) == ["node/1", "way/2", "way/3"]
    assert list(g.geom_type) == ["Point", "LineString", "Polygon"]
    assert g.loc[0, "name"] == "Aries"
    assert sources.parse_overpass({"elements": []}).empty


def test_overpass_query_orders_bbox_south_west_north_east():
    q = sources.overpass_query((20.0, -30.0, 21.0, -29.0))
    assert "(-30.0,20.0,-29.0,21.0)" in q


def test_parse_ckan_picks_latest_quarter():
    payload = {"result": {"metadata_modified": "2026-08-01T10:00:00", "resources": [
        {"name": "REEA 2025 Quarter 1 Metadata", "format": "PDF", "url": "https://x/a.pdf",
         "last_modified": "2025-07-29"},
        {"name": "REEA_OR_2026_Q2", "format": "SHP", "url": "https://x/b.zip", "created": "2026-08-01"},
    ]}}
    label, files = sources.parse_ckan(payload)
    assert label == "REEA 2026 Q2" and len(files) == 2


def test_parse_gcca_page():
    html = """<a href="/wp-content/uploads/2025/11/27.1-GCCA_2025_Update_31102025_publish.pdf">x</a>
              <a href="https://www.ntcsa.co.za/wp-content/uploads/2026/10/GCCA-2026-GIS.zip">y</a>
              <a href="/about/">about</a><a href="/files/Annual-report.pdf">ar</a>"""
    label, files = sources.parse_gcca_page(html, "https://www.ntcsa.co.za/gcca/")
    assert label.startswith("GCCA 2026 (2 files")
    assert files[0].startswith("https://www.ntcsa.co.za/wp-content/uploads/2025/11/")


# -- full run with fake sources -----------------------------------------------

def _workspace(tmp_path):
    shutil.copy(ROOT / "watch.yaml", tmp_path / "watch.yaml")
    (tmp_path / "areas").mkdir()
    shutil.copy(ROOT / "areas" / "demo_sites.geojson", tmp_path / "areas")
    return tmp_path


def test_run_baseline_then_change(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    site_a = gpd.read_file(ws / "areas" / "demo_sites.geojson").query("site_id == 'A'")
    inside = site_a.geometry.iloc[0].centroid.buffer(0.01)
    state = {"status": "Designated", "files": ["a.pdf"]}

    def fake_wdpa(cfg, bbox, today=None):
        g = gpd.GeoDataFrame({"WDPAID": [7], "NAME": ["Test reserve"], "STATUS": [state["status"]]},
                             geometry=[inside], crs=4326)
        rel = sources.normalise_wdpa(g)
        rel.label = f"WDPA {state['status']}"
        return rel

    def fake_gcca(cfg, bbox, today=None):
        return sources.Release(label=f"GCCA {len(state['files'])}", files=state["files"])

    def broken(cfg, bbox, today=None):
        raise RuntimeError("site down")

    monkeypatch.setitem(sources.FETCHERS, "wdpa", fake_wdpa)
    monkeypatch.setitem(sources.FETCHERS, "gcca", fake_gcca)
    monkeypatch.setitem(sources.FETCHERS, "osm_power", broken)
    monkeypatch.setitem(sources.FETCHERS, "reea", broken)

    res, md = cli.run(ws, "watch.yaml", today=dt.date(2026, 12, 1))
    st = {r["key"]: r["status"] for r in res}
    assert st == {"wdpa": "baseline", "gcca": "baseline", "osm_power": "error", "reea": "error"}
    assert "site down" in md
    snap = json.loads((ws / "state" / "snapshots" / "wdpa.json").read_text())
    assert snap["7"]["areas"] == ["A"]
    assert "geometry" not in json.dumps(snap)  # no coordinates stored

    state["status"] = "Proposed"
    state["files"] = ["a.pdf", "b.zip"]
    res, md = cli.run(ws, "watch.yaml", today=dt.date(2027, 1, 1))
    st = {r["key"]: r["status"] for r in res}
    assert st["wdpa"] == "changed" and st["gcca"] == "changed"
    assert "### Demo site A" in md and "'Designated' -> 'Proposed'" in md
    assert "added: b.zip" in md

    res, md = cli.run(ws, "watch.yaml", today=dt.date(2027, 1, 2))
    assert {r["key"]: r["status"] for r in res}["gcca"] == "unchanged"
    assert "No changes near the watched sites." in md


def test_search_bbox_covers_buffered_areas():
    cfg_areas = cli.load_areas({"areas": [{"file": "areas/demo_sites.geojson", "id_field": "site_id",
                                           "name_field": "name"}]}, ROOT)
    w, s, e, n = cli.search_bbox(cfg_areas, CRS, 5000)
    tb = cfg_areas.total_bounds
    assert w < tb[0] and s < tb[1] and e > tb[2] and n > tb[3]
    assert 16 < w < 33 and -35 < s < -22


@pytest.mark.parametrize("key", ["wdpa", "osm_power", "reea", "gcca"])
def test_every_configured_source_has_a_fetcher(key):
    assert key in sources.FETCHERS


def test_pick_package_from_search():
    payload = {"result": {"results": [
        {"title": "South African Protected Areas Database", "name": "sapad"},
        {"title": "South African Renewable Energy EIA Application Database", "name": "x",
         "resources": []},
    ]}}
    assert sources.pick_package(payload)["result"]["name"] == "x"
    with pytest.raises(RuntimeError):
        sources.pick_package({"result": {"results": [{"title": "Other", "name": "o"}]}})
