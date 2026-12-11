#!/usr/bin/env python3
"""
Merges a fresh data build (tools/build_graph.py output) into the game's data/ folder.

Keeps everything people wrote by hand:
  - clues, aliases and genre in data/artists.json (matched by name)
  - extra links in data/manual_links.json (added on top of the build)
  - data/puzzles.json is never touched, only checked
Then prints a short report, including any scheduled puzzle that no longer works.

Usage: python3 tools/merge_into_data.py <build-output-folder> <data-folder>
"""
import json, os, sys
from collections import deque


def load(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dump_rows(rows, path):
    with open(path, "w", encoding="utf-8") as f:
        f.write("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]\n")


def main(build_dir, data_dir):
    new_artists = load(os.path.join(build_dir, "artists.json"), [])
    new_links = load(os.path.join(build_dir, "links.json"), [])
    if len(new_links) < 500:
        sys.exit(f"Refusing to merge: the build only has {len(new_links)} links, which looks broken.")
    old_artists = {a["name"]: a for a in load(os.path.join(data_dir, "artists.json"), [])}
    manual = load(os.path.join(data_dir, "manual_links.json"), [])

    # Links: the build, plus hand-added links (their songs are added to any matching pair)
    links = {tuple(sorted((l["a"], l["b"]))): l for l in new_links}
    for m in manual:
        key = tuple(sorted((m["a"], m["b"])))
        if key in links:
            titles = {s["title"].lower() for s in links[key]["songs"]}
            links[key]["songs"] += [s for s in m["songs"] if s["title"].lower() not in titles]
        else:
            links[key] = {"a": key[0], "b": key[1], "songs": m["songs"]}

    names = {n for k in links for n in k}
    by_name = {a["name"]: a for a in new_artists}
    artists = []
    for n in sorted(names, key=str.lower):
        row = {"name": n}
        src = by_name.get(n, {})
        if src.get("mbid"):
            row["mbid"] = src["mbid"]
        old = old_artists.get(n, {})
        for field in ("aliases", "genre", "clues"):
            if old.get(field):
                row[field] = old[field]
        artists.append(row)

    rows = sorted(links.values(), key=lambda l: (l["a"].lower(), l["b"].lower()))
    dump_rows(artists, os.path.join(data_dir, "artists.json"))
    dump_rows(rows, os.path.join(data_dir, "links.json"))

    # Report
    adj = {}
    for l in rows:
        adj.setdefault(l["a"], set()).add(l["b"])
        adj.setdefault(l["b"], set()).add(l["a"])

    def par(a, b):
        seen, q = {a: 0}, deque([a])
        while q:
            x = q.popleft()
            for y in adj.get(x, ()):
                if y not in seen:
                    seen[y] = seen[x] + 1
                    q.append(y)
        return seen.get(b)

    lost = [n for n in old_artists if n not in names]
    print(f"Artists: {len(old_artists)} -> {len(artists)}")
    print(f"Links:   {len(rows)} (songs: {sum(len(l['songs']) for l in rows)})")
    if lost:
        print(f"Artists no longer in the data ({len(lost)}): {', '.join(sorted(lost)[:40])}")
    puzzles = load(os.path.join(data_dir, "puzzles.json"), {}).get("schedule", [])
    for p in puzzles:
        d = par(p["start"], p["target"]) if p["start"] in adj and p["target"] in adj else None
        if d is None:
            print(f"WARNING: puzzle {p['date']} ({p['start']} -> {p['target']}) no longer connects")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
