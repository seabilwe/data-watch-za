"""Run the watch: python -m datawatch [--config watch.yaml] [--only wdpa,gcca]"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import traceback
from pathlib import Path

import geopandas as gpd
import pandas as pd
import yaml

from . import report, snapshot, sources


def load_areas(cfg, root: Path):
    frames = []
    for a in cfg["areas"]:
        g = gpd.read_file(root / a["file"])
        g = g.rename(columns={a["id_field"]: "area_id"})
        g["area_name"] = g[a.get("name_field", "area_id")] if a.get("name_field") else g["area_id"]
        g["area_id"] = g["area_id"].astype(str)
        frames.append(g[["area_id", "area_name", "geometry"]])
    areas = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), geometry="geometry", crs=frames[0].crs)
    if areas["area_id"].duplicated().any():
        raise ValueError("Watch area ids must be unique")
    return areas


def search_bbox(areas, crs, buffer_m):
    buf = areas.to_crs(crs).buffer(buffer_m).to_crs(4326)
    return tuple(round(v, 5) for v in buf.total_bounds)


def run(root: Path, config: str, only=None, today=None) -> tuple[list[dict], str]:
    today = today or dt.date.today()
    cfg = yaml.safe_load((root / config).read_text(encoding="utf-8"))
    state_dir = root / "state"
    snap_dir = state_dir / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    state_path = state_dir / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}

    areas = load_areas(cfg, root)
    area_names = dict(zip(areas["area_id"], areas["area_name"]))
    crs = cfg["crs"]
    buffer_m = float(cfg.get("buffer_km", 0)) * 1000.0
    bbox = search_bbox(areas, crs, buffer_m)
    areas_m = areas.to_crs(crs)

    results = []
    for key, scfg in cfg["sources"].items():
        if only and key not in only:
            continue
        prev = state.get(key, {})
        res = dict(key=key, title=scfg["title"], mode=scfg["mode"],
                   old_label=prev.get("label"), changes=[], files_added=[], files_removed=[])
        try:
            if scfg["mode"] == "features" and key == "wdpa" and prev.get("label"):
                # Skip the download when the newest release is the one we hold.
                newest = sources.wdpa_candidates(today)[0][0]
                if prev["label"] == f"WDPA {newest}":
                    res.update(status="unchanged", new_label=prev["label"])
                    results.append(res)
                    continue
            rel = sources.FETCHERS[key](scfg, bbox, today=today)
            res["new_label"] = rel.label
            res["note"] = rel.note
            if scfg["mode"] == "release":
                old_files = set(prev.get("files", []))
                res["files_added"] = sorted(set(rel.files) - old_files)
                res["files_removed"] = sorted(old_files - set(rel.files))
                if not prev:
                    res["status"] = "baseline"
                elif rel.label != prev.get("label") or res["files_added"] or res["files_removed"]:
                    res["status"] = "changed"
                else:
                    res["status"] = "unchanged"
                state[key] = {"label": rel.label, "files": rel.files}
            else:
                gdf = rel.gdf.to_crs(crs)
                snap = snapshot.build(gdf, areas_m, rel.id_col, rel.name_col, rel.attr_cols, buffer_m)
                snap_path = snap_dir / f"{key}.json"
                old = json.loads(snap_path.read_text()) if snap_path.exists() else None
                if old is None:
                    res["status"] = "baseline"
                else:
                    res["changes"] = snapshot.diff(old, snap)
                    res["status"] = "changed" if res["changes"] else "unchanged"
                snap_path.write_text(json.dumps(snap, indent=1, sort_keys=True))
                state[key] = {"label": rel.label, "features": len(snap)}
            state[key]["checked"] = today.isoformat()
        except Exception as e:  # one broken source must not hide the others
            res.update(status="error", error=f"{type(e).__name__}: {e}")
            traceback.print_exc()
        results.append(res)

    state_path.write_text(json.dumps(state, indent=1, sort_keys=True))
    md = report.render(today.isoformat(), results, area_names)
    return results, md


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default="watch.yaml")
    ap.add_argument("--root", default=".")
    ap.add_argument("--only", default="", help="comma-separated source keys")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    only = [s for s in args.only.split(",") if s]

    results, md = run(root, args.config, only or None)
    today = dt.date.today().isoformat()
    (root / "reports").mkdir(exist_ok=True)
    (root / "reports" / f"{today}.md").write_text(md, encoding="utf-8")
    (root / "reports" / "latest.md").write_text(md, encoding="utf-8")
    print(md)

    changed = any(r["status"] == "changed" for r in results)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
            fh.write(f"changed={'true' if changed else 'false'}\n")
            fh.write(f"report=reports/{today}.md\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(md)
    if results and all(r["status"] == "error" for r in results):
        sys.exit(1)


if __name__ == "__main__":
    main()
