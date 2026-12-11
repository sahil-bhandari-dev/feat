#!/usr/bin/env python3
"""
Feat. data pipeline: builds the artist-feature graph the game runs on.

Sources
  - ListenBrainz (listenbrainz.org): which artists are popular, and each
    artist's most-played songs, including every artist credited on them.
  - MusicBrainz (musicbrainz.org): looks up artists you add by name in seeds.txt.

Outputs (in --out, default ./output)
  graph.json             artists + feature links (the game's data)
  artists.csv            one row per artist, with empty clue columns for you to fill
  puzzles_suggested.csv  candidate daily pairs with par and an example route
  report.txt             health check: coverage, dead ends, par spread

Only uses the Python standard library. Responses are cached in .cache/, so a
second run is fast and an interrupted run picks up where it stopped.

Usage
  python3 build_graph.py                 # top 500 artists + seeds.txt
  python3 build_graph.py --top 1000
  python3 build_graph.py --min-listens 2000 --seeds my_seeds.txt
"""
import argparse, csv, hashlib, json, os, random, re, sys, time, urllib.error, urllib.parse, urllib.request
from collections import defaultdict, deque, Counter

LB = "https://api.listenbrainz.org/1"
MB = "https://musicbrainz.org/ws/2"
USER_AGENT = "FeatDailyGame/0.1 (prototype; contact: set CONTACT env var)"

# Song titles that usually mean "not a real release". These don't count as links.
# Remixes DO count by default: guest verses on remixes (Old Town Road, Despacito,
# Savage) are some of the best-known features. Use --no-remixes to drop them.
SKIP_TITLE = re.compile(
    r"\b(live|acoustic|instrumental|karaoke|sped up|slowed|reverb|"
    r"a cappella|acapella|demo|cover|medley|interlude|skit)\b",
    re.I,
)
REMIX_TITLE = re.compile(r"\b(remix|rmx)\b", re.I)


# --------------------------------------------------------------------------- fetching

class Fetcher:
    """HTTP GET with on-disk cache, polite rate limits and retries."""

    def __init__(self, cache_dir=".cache", verbose=True):
        self.cache_dir = cache_dir
        self.verbose = verbose
        self.last = defaultdict(float)
        self.gap = {"musicbrainz.org": 1.5, "api.listenbrainz.org": 0.4}
        os.makedirs(cache_dir, exist_ok=True)
        contact = os.environ.get("CONTACT")
        self.failures = []
        self.lb_token = (os.environ.get("LB_TOKEN") or "").strip()
        if not self.lb_token and os.path.exists("lb_token.txt"):
            with open("lb_token.txt", encoding="utf-8") as f:
                self.lb_token = f.read().strip()
        self.logfile = open("fetch_log.txt", "a", encoding="utf-8")
        self.ua = USER_AGENT.replace("set CONTACT env var", contact) if contact else USER_AGENT

    def get(self, url):
        key = hashlib.sha1(url.encode()).hexdigest()
        path = os.path.join(self.cache_dir, key + ".json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        host = urllib.parse.urlparse(url).netloc
        for attempt in range(6):
            wait = self.gap.get(host, 0.5) - (time.time() - self.last[host])
            if wait > 0:
                time.sleep(wait)
            self.last[host] = time.time()
            headers = {"User-Agent": self.ua, "Accept": "application/json"}
            if host == "api.listenbrainz.org" and self.lb_token:
                headers["Authorization"] = f"Token {self.lb_token}"
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    data = json.loads(r.read().decode("utf-8") or "null")
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    data = None
                    break
                if e.code in (429, 500, 502, 503, 504):
                    told = float(e.headers.get("Retry-After") or e.headers.get("X-RateLimit-Reset-In") or 0)
                    pause = max(told, 2 * 2 ** attempt)  # 2, 4, 8, 16, 32, 64s
                    self.log(f"  {e.code} from {host}, waiting {pause:.0f}s")
                    time.sleep(min(pause, 90))
                    continue
                if e.code == 401 and host == "api.listenbrainz.org":
                    raise SystemExit(
                        "\nListenBrainz refused the request: it now needs your free user token.\n"
                        + ("The token you gave was not accepted. Copy it again from listenbrainz.org/settings/\n" if self.lb_token else
                           "1. Sign in at https://listenbrainz.org (free).\n"
                           "2. Open https://listenbrainz.org/settings/ and copy your User token.\n"
                           "3. Save it as lb_token.txt in this folder, or run with LB_TOKEN=\"your-token\" in front.\n")
                        + "Everything downloaded so far is saved, so the next run picks up where this one stopped.")
                # Any other error (400, 403, ...) is about this one request: skip it, don't stop the run
                body = ""
                try:
                    body = e.read().decode("utf-8", "replace")[:200]
                except Exception:
                    pass
                self.fail(url, f"HTTP {e.code} {body}")
                return None
            except Exception as e:  # timeouts, dropped connections, half-read responses
                self.log(f"  network problem ({type(e).__name__}: {e}), retrying in {2 * 2 ** attempt}s")
                self.logfile.write(f"retry {url} {type(e).__name__}: {e}\n")
                time.sleep(2 * 2 ** attempt)
        else:
            self.fail(url, "gave up after 6 tries")
            return None
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return data

    def fail(self, url, why):
        self.failures.append((url, why))
        self.log(f"  skipping: {why[:80]}")
        self.logfile.write(f"FAIL {url} {why}\n")
        self.logfile.flush()

    def log(self, msg):
        if self.verbose:
            print(msg, file=sys.stderr)


# --------------------------------------------------------------------------- sources

def top_artists(fetch, n):
    """Most-listened artists on ListenBrainz, all time."""
    out, seen, offset = [], set(), 0
    while len(out) < n and offset < n * 3:
        q = urllib.parse.urlencode({"count": 100, "offset": offset, "range": "all_time"})
        data = fetch.get(f"{LB}/stats/sitewide/artists?{q}") or {}
        rows = (data.get("payload") or {}).get("artists") or []
        if not rows:
            break
        for r in rows:
            mbid = r.get("artist_mbid") or (r.get("artist_mbids") or [None])[0]
            if not mbid or mbid in seen:
                continue
            seen.add(mbid)
            out.append({"mbid": mbid, "name": r.get("artist_name", "").strip(), "listens": int(r.get("listen_count") or 0)})
            if len(out) >= n:
                break
        offset += 100
    return out


def lookup_seed(fetch, name):
    """Find an artist on MusicBrainz by name. Returns the best match or None."""
    q = urllib.parse.urlencode({"query": f'artist:"{name}"', "limit": 5, "fmt": "json"})
    data = fetch.get(f"{MB}/artist?{q}") or {}
    hits = data.get("artists") or []
    if not hits:
        return None
    exact = [h for h in hits if norm(h.get("name", "")) == norm(name)]
    h = (exact or hits)[0]
    return {"mbid": h["id"], "name": h.get("name", name), "listens": 0, "seed": True}


def artist_name_from_mb(fetch, mbid):
    data = fetch.get(f"{MB}/artist/{mbid}?fmt=json") or {}
    return data.get("name")


def top_recordings(fetch, mbid):
    """An artist's most-played songs on ListenBrainz, with every credited artist."""
    data = fetch.get(f"{LB}/popularity/top-recordings-for-artist/{mbid}")
    if isinstance(data, dict):  # tolerate a wrapped response
        data = data.get("recordings") or data.get("payload") or []
    return data or []


# --------------------------------------------------------------------------- helpers

def norm(s):
    import unicodedata
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]", "", s.lower())


def clean_title(t):
    """Drop '(feat. X)' / '[with X]' tails so the song shows by its plain name."""
    t = re.sub(r"\s*[\(\[](feat\.?|ft\.?|featuring|with)\s[^\)\]]*[\)\]]", "", t or "", flags=re.I)
    return t.strip()


def read_seeds(path):
    if not path or not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        out = []
        for l in f:
            l = l.strip()
            if not l or l.startswith("#"):
                continue
            name, _, mbid = l.partition("|")   # "Name | musicbrainz-id" pins the exact artist
            out.append((name.strip(), mbid.strip() or None))
        return out


def read_fixes(path):
    """fixes.json: {"rename": {mbid: "Display name"}, "block": [mbid, ...]}"""
    if not path or not os.path.exists(path):
        return {"rename": {}, "block": []}
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    return {"rename": d.get("rename", {}), "block": d.get("block", [])}


def bfs(adj, a, b):
    prev = {a: None}
    q = deque([a])
    while q:
        x = q.popleft()
        if x == b:
            break
        for y in adj[x]:
            if y not in prev:
                prev[y] = x
                q.append(y)
    if b not in prev:
        return None
    path, x = [], b
    while x is not None:
        path.append(x)
        x = prev[x]
    return path[::-1]


# --------------------------------------------------------------------------- build

def build(fetch, top_n=500, seeds=(), min_listens=500, expand=0, remixes=True, log=print, fixes=None, expand_max=150):
    fixes = fixes or {"rename": {}, "block": []}
    blocked = set(fixes["block"])
    log(f"1/4  Top {top_n} artists from ListenBrainz…")
    artists = {a["mbid"]: a for a in top_artists(fetch, top_n)}
    log(f"     got {len(artists)}")

    if seeds:
        log(f"2/4  Looking up {len(seeds)} seed artists on MusicBrainz (about 1 per second)…")
        missing = []
        for seed in seeds:
            name, pinned = seed if isinstance(seed, tuple) else (seed, None)
            if pinned:
                artists.setdefault(pinned, {"mbid": pinned, "name": name, "listens": 0, "seed": True})
                continue
            hit = lookup_seed(fetch, name)
            if not hit:
                missing.append(name)
                continue
            artists.setdefault(hit["mbid"], hit)
        if missing:
            log(f"     not found: {', '.join(missing)}")
    else:
        log("2/4  No seeds file, skipping")

    for m in blocked:
        artists.pop(m, None)
    for m, a in artists.items():
        if m in fixes["rename"]:
            a["name"] = fixes["rename"][m]
    log(f"3/4  Reading top songs for {len(artists)} artists…")
    pair_best = {}            # (mbidA, mbidB) -> (listens, title, credit)
    pair_songs = defaultdict(dict)  # (mbidA, mbidB) -> {normalised title: (title, listens)}

    def note_song(a, b, title, listens):
        key = norm(title)
        old = pair_songs[(a, b)].get(key)
        if not old or listens > old[1]:
            pair_songs[(a, b)][key] = (title, listens)
    outside = Counter()       # collaborators not in the set -> how many set artists they link to
    outside_links = defaultdict(list)
    kept = skipped = got = 0
    ids = list(artists)
    for k, mbid in enumerate(ids, 1):
        if k % 25 == 0 or k == len(ids):
            log(f"     {k}/{len(ids)}")
        recs = top_recordings(fetch, mbid)
        got += 1 if recs else 0
        for r in recs:
            credited = list(dict.fromkeys(r.get("artist_mbids") or []))
            if len(credited) < 2:
                continue
            title = r.get("recording_name") or ""
            listens = int(r.get("total_listen_count") or 0)
            if listens < min_listens or SKIP_TITLE.search(title) or (not remixes and REMIX_TITLE.search(title)):
                skipped += 1
                continue
            kept += 1
            for i in range(len(credited)):
                for j in range(i + 1, len(credited)):
                    a, b = sorted((credited[i], credited[j]))
                    if a in blocked or b in blocked:
                        continue
                    if a in artists and b in artists:
                        note_song(a, b, clean_title(title), listens)
                        old = pair_best.get((a, b))
                        if not old or listens > old[0]:
                            pair_best[(a, b)] = (listens, clean_title(title), r.get("artist_name", ""))
                    elif expand and (a in artists) != (b in artists):
                        o = b if a in artists else a
                        s = a if a in artists else b
                        outside[o] += 1
                        outside_links[o].append((s, listens, clean_title(title), r.get("artist_name", "")))

    if expand:
        reach = {o: len({s for s, *_ in outside_links[o]}) for o in outside}
        added = sorted((o for o in outside if reach[o] >= expand), key=lambda o: -reach[o])[:expand_max]
        log(f"     adding {len(added)} frequent collaborators outside the top list (linked to {expand}+ artists)")
        for o in added:
            name = fixes["rename"].get(o) or artist_name_from_mb(fetch, o) or o
            artists[o] = {"mbid": o, "name": name, "listens": 0, "expanded": True}
            for s, listens, title, credit in outside_links[o]:
                a, b = sorted((o, s))
                note_song(a, b, title, listens)
                old = pair_best.get((a, b))
                if not old or listens > old[0]:
                    pair_best[(a, b)] = (listens, title, credit)

    log(f"     song lists downloaded: {got}/{len(ids)} artists (failures are listed in fetch_log.txt; just run again to retry them)")
    log(f"     songs used: {kept}, skipped (live/karaoke/too obscure etc.): {skipped}, links: {len(pair_best)}")
    log(f"     songs per link: {sum(len(v) for v in pair_songs.values())} songs across {len(pair_songs)} links")
    build.pair_songs = pair_songs
    return artists, pair_best


def write_game_data(artists, pair_songs, out_dir, max_songs=12, log=print):
    """Writes artists.json and links.json in the game's data/ format (only artists with links)."""
    by_name, remap = {}, {}
    for m, a in sorted(artists.items(), key=lambda kv: -kv[1]["listens"]):
        key = norm(a["name"])
        if key in by_name:
            remap[m] = by_name[key]
        else:
            by_name[key] = m
    merged = defaultdict(dict)
    for (a, b), songs in pair_songs.items():
        a, b = remap.get(a, a), remap.get(b, b)
        if a == b or a not in artists or b not in artists:
            continue
        k = tuple(sorted((a, b), key=lambda m: artists[m]["name"].lower()))
        for key, (title, listens) in songs.items():
            old = merged[k].get(key)
            if not old or listens > old[1]:
                merged[k][key] = (title, listens)
    linked = {m for k in merged for m in k}
    arts = sorted((artists[m] for m in linked), key=lambda a: a["name"].lower())
    with open(os.path.join(out_dir, "artists.json"), "w", encoding="utf-8") as f:
        f.write("[\n" + ",\n".join(json.dumps({"name": a["name"], "mbid": a["mbid"], "listens": a["listens"]}, ensure_ascii=False) for a in arts) + "\n]\n")
    rows = []
    for (a, b), songs in sorted(merged.items(), key=lambda kv: (artists[kv[0][0]]["name"].lower(), artists[kv[0][1]]["name"].lower())):
        top = sorted(songs.values(), key=lambda x: -x[1])[:max_songs]
        rows.append(json.dumps({"a": artists[a]["name"], "b": artists[b]["name"],
                                "songs": [{"title": t, "plays": l} for t, l in top]}, ensure_ascii=False))
    with open(os.path.join(out_dir, "links.json"), "w", encoding="utf-8") as f:
        f.write("[\n" + ",\n".join(rows) + "\n]\n")
    log(f"     game data: {len(arts)} artists, {len(rows)} links, {sum(min(len(v), max_songs) for v in merged.values())} songs -> artists.json, links.json")


def write_outputs(artists, pair_best, out_dir, min_degree=5, puzzles=300, seed=7, log=print):
    log("4/4  Writing files…")
    os.makedirs(out_dir, exist_ok=True)

    # Merge artists whose names normalise the same (keeps the most listened one)
    by_name = {}
    remap = {}
    for m, a in sorted(artists.items(), key=lambda kv: -kv[1]["listens"]):
        key = norm(a["name"])
        if key in by_name:
            remap[m] = by_name[key]
        else:
            by_name[key] = m
    adj = defaultdict(dict)
    for (a, b), (listens, title, credit) in pair_best.items():
        a, b = remap.get(a, a), remap.get(b, b)
        if a == b:
            continue
        old = adj[a].get(b)
        if not old or listens > old[0]:
            adj[a][b] = adj[b][a] = (listens, title, credit)
    keep = [m for m in artists if m not in remap]
    keep.sort(key=lambda m: (-len(adj[m]), artists[m]["name"].lower()))
    idx = {m: i for i, m in enumerate(keep)}

    graph = {
        "meta": {"built": time.strftime("%Y-%m-%d %H:%M"), "artists": len(keep),
                 "links": sum(len(v) for v in adj.values()) // 2,
                 "sources": ["ListenBrainz popularity", "MusicBrainz artist data"]},
        "artists": [{"id": idx[m], "mbid": m, "name": artists[m]["name"], "listens": artists[m]["listens"],
                     "degree": len(adj[m])} for m in keep],
        "edges": [],
    }
    for a in keep:
        for b, (listens, title, credit) in adj[a].items():
            if b in idx and idx[a] < idx[b]:
                graph["edges"].append([idx[a], idx[b], title, listens])
    with open(os.path.join(out_dir, "graph.json"), "w", encoding="utf-8") as f:
        json.dump(graph, f, ensure_ascii=False, separators=(",", ":"))

    # artists.csv, keeping any clues you already wrote
    csv_path = os.path.join(out_dir, "artists.csv")
    old = {}
    if os.path.exists(csv_path):
        with open(csv_path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                old[row.get("mbid")] = row
    cols = ["name", "mbid", "links", "genre", "clue_1_who", "clue_2_song_or_fact", "aliases"]
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for m in keep:
            o = old.get(m, {})
            w.writerow({"name": artists[m]["name"], "mbid": m, "links": len(adj[m]),
                        "genre": o.get("genre", ""), "clue_1_who": o.get("clue_1_who", ""),
                        "clue_2_song_or_fact": o.get("clue_2_song_or_fact", ""), "aliases": o.get("aliases", "")})

    # Puzzle suggestions: both ends well connected, par 2–5
    rng = random.Random(seed)
    strong = [m for m in keep if len(adj[m]) >= min_degree]
    sugg, seen = [], set()
    tries = 0
    while len(sugg) < puzzles and tries < puzzles * 40 and len(strong) > 1:
        tries += 1
        a, b = rng.sample(strong, 2)
        if (a, b) in seen or (b, a) in seen:
            continue
        seen.add((a, b))
        p = bfs(adj, a, b)
        if not p or not 2 <= len(p) - 1 <= 5:
            continue
        route = " → ".join(f'{artists[x]["name"]}' + (f' ("{adj[x][p[i+1]][1]}")' if i < len(p) - 1 else "")
                           for i, x in enumerate(p))
        sugg.append({"start": artists[a]["name"], "target": artists[b]["name"], "par": len(p) - 1,
                     "start_links": len(adj[a]), "target_links": len(adj[b]), "example_route": route})
    sugg.sort(key=lambda r: (r["par"], -min(r["start_links"], r["target_links"])))
    with open(os.path.join(out_dir, "puzzles_suggested.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["start", "target", "par", "start_links", "target_links", "example_route"])
        w.writeheader()
        w.writerows(sugg)

    # Report
    comp_seen, biggest = set(), 0
    for m in keep:
        if m in comp_seen or not adj[m]:
            continue
        size, q = 0, deque([m])
        comp_seen.add(m)
        while q:
            x = q.popleft()
            size += 1
            for y in adj[x]:
                if y not in comp_seen:
                    comp_seen.add(y)
                    q.append(y)
        biggest = max(biggest, size)
    isolated = [artists[m]["name"] for m in keep if not adj[m]]
    degs = sorted((len(adj[m]) for m in keep), reverse=True)
    par_hist = Counter(s["par"] for s in sugg)
    hubs = sorted(keep, key=lambda m: -len(adj[m]))[:15]
    lines = [
        "Feat. data report", "=" * 40,
        f"Artists:                 {len(keep)}",
        f"Feature links:           {graph['meta']['links']}",
        f"Connected to the main web: {biggest} ({biggest / max(1, len(keep)):.0%})",
        f"No links at all (dead ends): {len(isolated)}",
        f"Well connected ({min_degree}+ links): {len(strong)}  <- good puzzle ends",
        f"Median links per artist: {degs[len(degs) // 2] if degs else 0}",
        "",
        "Suggested puzzles by par: " + ", ".join(f"par {k}: {v}" for k, v in sorted(par_hist.items())),
        "",
        "Biggest hubs (most links):",
        *[f"  {artists[m]['name']}: {len(adj[m])}" for m in hubs],
        "",
        "Dead ends (no features found; check spelling or remove):",
        "  " + (", ".join(isolated[:80]) + (" …" if len(isolated) > 80 else "") if isolated else "none"),
    ]
    with open(os.path.join(out_dir, "report.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    log("\n".join(lines))
    log(f"\nDone. Files are in {os.path.abspath(out_dir)}")
    return graph


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build the Feat. artist-feature graph.")
    ap.add_argument("--top", type=int, default=1000, help="how many top ListenBrainz artists to start from (default 1000)")
    ap.add_argument("--fixes", default="fixes.json", help="name fixes and blocked artists (default fixes.json)")
    ap.add_argument("--expand-max", type=int, default=150, help="most outside collaborators to add (default 150)")
    ap.add_argument("--seeds", default="seeds.txt", help="file of extra artist names, one per line (default seeds.txt)")
    ap.add_argument("--min-listens", type=int, default=500, help="ignore songs with fewer ListenBrainz listens (default 500)")
    ap.add_argument("--expand", type=int, default=3, help="also add outside collaborators linked to N+ artists (0 = off, default 3)")
    ap.add_argument("--min-degree", type=int, default=5, help="links an artist needs to be a puzzle end (default 5)")
    ap.add_argument("--no-remixes", action="store_true", help="don't count features that only appear on remixes")
    ap.add_argument("--out", default="output", help="output folder (default ./output)")
    ap.add_argument("--cache", default=".cache", help="cache folder (default ./.cache)")
    args = ap.parse_args(argv)
    fetch = Fetcher(args.cache)
    artists, pairs = build(fetch, args.top, read_seeds(args.seeds), args.min_listens, args.expand, not args.no_remixes,
                           fixes=read_fixes(args.fixes), expand_max=args.expand_max)
    write_outputs(artists, pairs, args.out, args.min_degree)
    write_game_data(artists, build.pair_songs, args.out)


if __name__ == "__main__":
    main()
