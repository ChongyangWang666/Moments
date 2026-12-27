"""Rebuild the read-only OSM index from dated Overpass snapshots.

This tool is only for data maintainers. Normal builds use the shipped index.
Run with --download only when regenerating data, not on user machines.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import time
import zlib

import numpy as np
from opencc import OpenCC
import shapely as shp

DATE = "2026-12-26T00:00:00Z"
# Four open relations in the December extract. Use a consistent earlier
# provincial snapshot instead of drawing synthetic edges across the gaps.
DATES = {"p153292": "2026-11-01T00:00:00Z"}
ROOT = Path(__file__).resolve().parents[1]
SCALE = 10_000_000  # OSM native precision, in tenths of a microdegree
TO_SIMPLIFIED = OpenCC("t2s")
# Audit of subarea membership in this snapshot. Some districts lack a link.
MISSING = {
    2751616: 239064, 2751619: 239064,  # Tacheng
    **dict.fromkeys(range(2755366, 2755376), 2755376),  # Suihua
    2777837: 2777847, 4566399: 3283765, 5684760: 2770977, 5684762: 2770977,
}
# Prefer the administrative hierarchy over duplicate management-area links.
PREFERRED = {
    239064: 153310, 239062: 153310, 4590587: 3308626, 3263974: 3263977,
    4820132: 3442995, 4820114: 3442995, 4820130: 3442995,
}
HK = {2558879, 2558880, 2558881, 2558883, 2670978, 2800200, 2800201,
      2800276, 2800277, 7351646, 8189562, 8191142, 8368100, 8477820,
      8480494, 8480823, 9159733, 9159737}
MO = {5758865, 5758866, 5758867, 9506156, 9506168, 12107627, 12107628, 12107629}
META = 'rel(270056)->.root;rel(r.root:"subarea")["admin_level"="4"]->.provs;rel(r.provs:"subarea")["admin_level"="5"]->.cities;(.provs;.cities;);out body;(rel(r.cities:"subarea")["admin_level"="6"];rel(r.provs:"subarea")["admin_level"="6"];);out tags;rel["boundary"="administrative"]["ISO3166-1"~"^(HK|MO|TW)$"];out body;'
TAIWAN = 'rel(449220)->.tw;rel(r.tw:"subarea")["admin_level"="4"]->.c;.c out geom;'
EXTRA = ('rel(449220)->.tw;rel(r.tw:"subarea")["admin_level"="4"]->.c;'
         '(rel(r.c:"subarea");rel(id:' + ",".join(map(str,sorted(set(MISSING) | HK | MO))) + '););out geom;')


def provincial_query(osm_id):
    return (f'rel({osm_id})->.p;rel(r.p:"subarea")["admin_level"="5"]->.c;'
            '(.p;.c;rel(r.c:"subarea")["admin_level"="6"];'
            'rel(r.p:"subarea")["admin_level"="6"];);out geom;')


def read(path):
    data = json.loads(path.read_bytes())
    if data.get("remark") or not data["elements"]:
        raise ValueError(f"Incomplete OSM extract: {path}")
    return data["elements"]


def download(directory, key, query):
    file = directory / (key + ".json")
    if file.exists():
        return
    temp = file.with_suffix(".part")
    query = f'[out:json][timeout:110][date:"{DATES.get(key, DATE)}"];' + query
    subprocess.run(["curl", "-fsSL", "--compressed", "--max-time", "360", "-G",
                    "--data-urlencode", "data=" + query, "-A",
                    "Moments/0.4.5 (github.com/ChongyangWang666/Moments)",
                    "-o", str(temp), "https://overpass-api.de/api/interpreter"], check=True)
    read(temp)
    temp.replace(file)
    time.sleep(3)


def children(r):
    return [m["ref"] for m in r.get("members", [])
            if m["type"] == "relation" and m["role"] == "subarea"]


def level(r):
    return int(r["tags"].get("admin_level", 0))


def label(r):
    t = r["tags"]
    s = t.get("name:zh-Hans") or t.get("name:zh") or t["name"]
    return TO_SIMPLIFIED.convert(s.split()[0])


def names(meta, tw, extra):
    parents = defaultdict(set)
    records = {r["id"]: r for r in meta + extra}
    for r in meta:
        if level(r) in (4, 5):
            for i in children(r):
                parents[i].add(r["id"])
    for i, parent in MISSING.items():
        parents[i].add(parent)
    for i, parent in PREFERRED.items():
        assert parent in parents[i]
        parents[i] = {parent}

    def mainland(r):
        if level(r) == 4:
            return [label(r)]
        parent, = parents[r["id"]]
        return mainland(records[parent]) + [label(r)]

    result = {}
    for r in list(meta) + [records[i] for i in MISSING]:
        l = level(r)
        if l in (4, 5, 6):
            result[r["id"]] = (l, " · ".join(mainland(r)))
    for i in HK | MO:
        prefix = "香港特别行政区" if i in HK else "澳门特别行政区"
        result[i] = (6, prefix + " · " + label(records[i]))
    for r in tw:
        if level(r) != 4:
            continue
        prefix = "台湾省 · " + label(r)
        result[r["id"]] = (5, prefix)
        for i in children(r):
            result[i] = (6, prefix + " · " + label(records[i]))
    return result


def geometry(r):
    # Form rings from member ways, including inner rings and disconnected islands.
    ways = [m for m in r["members"] if m["type"] == "way"
            and m["role"] in ("outer", "inner", "")]
    segments = [[(p["lon"], p["lat"]) for p in w["geometry"]] for w in ways]
    endpoints = Counter(p for s in segments for p in (s[0], s[-1]))
    if any(n % 2 for n in endpoints.values()):
        raise ValueError(f"Unclosed ways {r['id']} {label(r)}")
    lines = shp.MultiLineString(segments)
    area = shp.build_area(lines)
    if area.is_empty or not area.is_valid:
        raise ValueError(f"Invalid area {r['id']} {label(r)}")
    return area


def encode(polygon):
    raw = bytearray()
    for ring in [polygon.exterior, *polygon.interiors]:
        xy = np.rint(np.asarray(ring.coords)[:-1] * SCALE).astype("<i4")
        xy[1:] = np.diff(xy, axis=0)
        raw.extend(struct.pack("<I", len(xy)))
        raw.extend(xy.tobytes())
    return zlib.compress(raw, 6)


def build(directory, target, fetch):
    directory.mkdir(exist_ok=True, parents=True)
    if fetch:
        for name, query in [("meta", META), ("taiwan", TAIWAN), ("extra", EXTRA)]:
            download(directory, name, query)
    meta = read(directory / "meta.json")
    tw = read(directory / "taiwan.json")
    extra = read(directory / "extra.json")
    titles = names(meta, tw, extra)
    provinces = sorted(r["id"] for r in meta if level(r) == 4)
    if len(provinces) != 31 or len(titles) != 3637:
        raise ValueError("Unexpected OSM snapshot coverage. Check relations before publishing.")
    if fetch:
        for i in provinces:
            download(directory, f"p{i}", provincial_query(i))
    temp = target.with_suffix(".building")
    if temp.exists():
        raise FileExistsError(temp)
    db = sqlite3.connect(temp)
    db.executescript("""
        PRAGMA user_version=1;
        CREATE TABLE metadata(snapshot TEXT, source TEXT, license TEXT);
        CREATE TABLE regions(id INTEGER PRIMARY KEY, priority INTEGER, name TEXT);
        CREATE TABLE parts(id INTEGER PRIMARY KEY, region INTEGER, area REAL, rings BLOB);
        CREATE VIRTUAL TABLE bounds USING rtree(id, west, east, south, north);
    """)
    db.execute("INSERT INTO metadata VALUES(?,?,?)", (DATE, "© OpenStreetMap contributors", "ODbL-1.0"))
    db.execute("CREATE TABLE snapshot_overrides(province INTEGER PRIMARY KEY, snapshot TEXT)")
    db.executemany("INSERT INTO snapshot_overrides VALUES(?,?)",
                   [(int(key[1:]), date) for key, date in DATES.items()])
    seen = set()
    count = 0
    try:
        for source in [f"p{i}" for i in provinces] + ["taiwan", "extra"]:
            print(source, flush=True)
            for r in sorted(read(directory / (source + ".json")), key=lambda r: r["id"]):
                i = r["id"]
                if i not in titles or i in seen:
                    continue
                geom = geometry(r)
                db.execute("INSERT INTO regions VALUES(?,?,?)", (i, *titles[i]))
                seen.add(i)
                for part in shp.get_parts(geom):
                    count += 1
                    x1, y1, x2, y2 = part.bounds
                    db.execute("INSERT INTO bounds VALUES(?,?,?,?,?)", (count, x1, x2, y1, y2))
                    db.execute("INSERT INTO parts VALUES(?,?,?,?)", (count, i, geom.area, encode(part)))
        if seen != set(titles):
            raise ValueError(f"Missing areas: {sorted(set(titles)-seen)}")
        db.commit()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        db.close()
    temp.replace(target)
    print(len(seen), "regions,", count, "polygons,", hashlib.sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path, help="local snapshot directory")
    cli.add_argument("--download", action="store_true", help="fetch missing files via Overpass")
    cli.add_argument("--output", type=Path, default=ROOT / "moments/data/china_admin.db")
    args = cli.parse_args()
    build(args.directory, args.output, args.download)
