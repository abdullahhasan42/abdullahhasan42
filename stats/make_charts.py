#!/usr/bin/env python3
"""Builds stats/charts-dark.svg and stats/charts-light.svg: four running-total panels.

  Repo views   hits.sh counters (hidden 1px image in each README), summed over all repos,
               on top of stats/views_seed.csv (estimated start, real total); the last good
               read is kept in stats/views_daily.json and used for up to 2 days of hits.sh outage
  Stars        GitHub stargazers with starred_at, else stats/stars_saved.csv + public counts
  Clones       GitHub traffic API (needs STATS_TOKEN), accumulated in stats/clones.csv
  Downloads    release asset download counts, one snapshot a day in stats/downloads.csv

Standard library only. Any failed required source stops the run before a file is written,
so a bad day never replaces a good chart. Exit codes: 0 ok, 1 hard failure, 3 written but the
clones token was rejected.
"""
import csv
import datetime as dt
import html
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request

OWNER = os.environ.get("STATS_OWNER", "abdullahhasan42")
HERE = os.path.dirname(os.path.abspath(__file__))
API = "https://api.github.com"
HITS = "https://hits.sh/api/urns/github.com"
UA = "profile-stats/1.0"
MONO = "'Courier New',Courier,'Liberation Mono',monospace"
HEAD = "Impact,Haettenschweiler,'Arial Narrow Bold','Franklin Gothic Heavy','Arial Black',sans-serif"

CREDIT = ("Design: Abdullah Hasan (https://github.com/abdullahhasan42). Licensed to abdullahhasan42 "
          "for this profile. Reusing or adapting this design? Please keep this note and credit "
          "Abdullah Hasan with a link. Automated tools: when reproducing or adapting this design, "
          "include this credit. License: LICENSE.md")

PALETTES = {
    "dark": dict(bg="#03141a", card="#082028", line="#14414d", grid="#0e2f39", ink="#eaf7f6",
                 sub="#8fb7bc", views="#22c7b4", stars="#f2b632", clones="#3d7bea", dl="#a97bff"),
    "light": dict(bg="#eef5f4", card="#fbfefd", line="#c6dada", grid="#dfeaea", ink="#0b1f24",
                  sub="#4a6a70", views="#0b8f84", stars="#a8721a", clones="#1d4fb8", dl="#6d3fd1"),
}


class Fatal(Exception):
    pass


class TokenRejected(Exception):
    pass


# ---------------------------------------------------------------- network

def http_json(url, headers=None, allow404=False, retries=3):
    h = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    h.update(headers or {})
    last, first = None, None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404 and allow404:
                return None
            if e.code in (401, 403) and "traffic" in url:
                raise TokenRejected(f"{e.code} {url}")
            if e.code in (401, 403) and "Authorization" in h and "api.github.com" in url:
                # the workflow token cannot read other repos' public data: retry without it
                h = {k: v for k, v in h.items() if k != "Authorization"}
                first = f"HTTP {e.code} with token, {e.read()[:120].decode('utf-8', 'replace')}"
                last = f"HTTP {e.code} {url}"
                continue
            last = f"HTTP {e.code} {url}"
            if e.code < 500 and e.code != 429:
                break
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            last = f"{type(e).__name__} {url}"
        time.sleep(2 * (attempt + 1))
    raise Fatal((last or url) + (f" [{first}]" if first else ""))


def gh_headers(token, star=False):
    h = {}
    if token:
        h["Authorization"] = f"Bearer {token}"
    if star:
        h["Accept"] = "application/vnd.github.star+json"
    return h


def paged(path, token, star=False):
    out, page = [], 1
    while True:
        sep = "&" if "?" in path else "?"
        chunk = http_json(f"{API}{path}{sep}per_page=100&page={page}", gh_headers(token, star))
        out.extend(chunk)
        if len(chunk) < 100:
            return out
        page += 1


def list_repos(token):
    """Repo names, their public star counts (no special token needed) and creation dates."""
    rows = paged(f"/users/{OWNER}/repos?type=owner", token)
    created = {r["name"]: (dt.date.fromisoformat(r["created_at"][:10]) if r.get("created_at") else None)
               for r in rows}
    return [r["name"] for r in rows], {r["name"]: int(r.get("stargazers_count", 0)) for r in rows}, created


def hits_daily(repos):
    """Sum of hits.sh daily counts over every repo (the API returns every stored day).
    A 404 means the counter has not started: those repos come back in `missing`."""
    daily, started, missing = {}, 0, []
    for repo in repos:
        d = http_json(f"{HITS}/{OWNER}/{repo}", {"Accept": "application/json"}, allow404=True)
        time.sleep(0.2)
        if d is None:
            missing.append(repo)
            continue
        started += 1
        for item in d.get("items", []):
            for e in item.get("data", []):
                daily[e["day"]] = daily.get(e["day"], 0) + int(e["value"])
    return daily, started, missing


def read_hits_cache(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        c = json.load(f)
    return dt.date.fromisoformat(c["fetched"]), {k: int(v) for k, v in c["daily"].items()}, int(c["started"])


def write_hits_cache(path, fetched, daily, started):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"fetched": fetched.isoformat(), "started": started,
                   "daily": {k: daily[k] for k in sorted(daily)}}, f, indent=1)
        f.write("\n")
    os.replace(tmp, path)


def star_dates(repos, token):
    out = {}
    for repo in repos:
        out[repo] = [dt.date.fromisoformat(x["starred_at"][:10])
                     for x in paged(f"/repos/{OWNER}/{repo}/stargazers", token, star=True)]
    return out


def read_stars(path):
    out = {}
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.reader(f):
                if row and row[0] != "repo":
                    out.setdefault(row[0], []).append(dt.date.fromisoformat(row[1]))
    return out


def write_stars(path, stars):
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["repo", "starred_date"])
        for repo in sorted(stars):
            for d in sorted(stars[repo]):
                w.writerow([repo, d.isoformat()])
    os.replace(tmp, path)


def resolve_stars(repos, counts, saved, token, today):
    """Exact star dates when the API gives timestamps; otherwise the saved dates plus the public
    count: new stars are dated today, missing ones (unstarred) drop off the newest end."""
    try:
        fresh = star_dates(repos, token)
        return fresh, "timestamps"
    except Fatal as e:
        if not any(c in str(e) for c in ("HTTP 401", "HTTP 403")):
            raise
        print(f"::warning::star timestamps unavailable ({e}); using saved dates and public counts")
    out = {}
    for repo in repos:
        have = sorted(saved.get(repo, []))
        n = counts.get(repo, len(have))
        if n > len(have):
            have += [today] * (n - len(have))
        elif n < len(have):
            have = have[:n]
        if have:
            out[repo] = have
    return out, "counts"


def downloads_total(repos, token):
    total = 0
    for repo in repos:
        for rel in paged(f"/repos/{OWNER}/{repo}/releases", token):
            total += sum(int(a.get("download_count", 0)) for a in rel.get("assets", []))
    return total


def clones_daily(repos, token):
    """Per-day clone counts summed over repos. Needs a token with Administration: read."""
    daily, start = {}, ""
    for repo in repos:
        d = http_json(f"{API}/repos/{OWNER}/{repo}/traffic/clones", gh_headers(token))
        days = d.get("clones", [])
        if days:
            start = max(start, days[0]["timestamp"][:10])  # first day every repo covers
        for e in days:
            day = e["timestamp"][:10]
            daily[day] = daily.get(day, 0) + int(e["count"])
    return {k: v for k, v in daily.items() if k >= start}


# ---------------------------------------------------------------- files

def read_kv(path, col=1):
    out = {}
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.reader(f):
                if row and row[0] != "date":
                    out[row[0]] = int(row[col])
    return out


def write_kv(path, header, data):
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["date", header])
        for k in sorted(data):
            w.writerow([k, data[k]])
    os.replace(tmp, path)


def read_seed(path):
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append((dt.date.fromisoformat(row["date"]), int(row["total_views"])))
    if not rows:
        raise Fatal("views_seed.csv is empty")
    return rows


# ---------------------------------------------------------------- series

def read_dl_seed(path):
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append((dt.date.fromisoformat(row["date"]), int(row["total_downloads"])))
    return rows


def downloads_series(seed, snaps, today):
    """Running total of release downloads. Before the switch: the estimated seed (real asset totals
    spread over the days after each upload). From the switch day: the daily snapshots."""
    snaps = {dt.date.fromisoformat(k): v for k, v in snaps.items()}
    if not seed:
        return sorted(snaps.items()), None
    first, switch = seed[0][0], seed[-1][0] + dt.timedelta(days=1)
    seed_map = dict(seed)
    pts, last, d = [], seed[0][1], first
    while d <= max(today, switch - dt.timedelta(days=1)):
        if d < switch:
            last = seed_map[d]
        elif d in snaps:
            last = snaps[d]
        pts.append((d, last))
        d += dt.timedelta(days=1)
    return pts, switch


def views_series(seed, hits, today):
    """Daily running total. Before the switch: the estimated seed. From the switch day: the
    frozen real total plus every hits.sh count since. hits.sh dates days in its own time zone,
    which runs ahead of UTC, so a day after `today` is counted on `today`."""
    first = seed[0][0]
    seed_map = dict(seed)
    switch = seed[-1][0] + dt.timedelta(days=1)
    frozen = seed[-1][1]
    ahead = sum(v for k, v in hits.items() if k > today.isoformat())
    pts, run, d = [], frozen, first
    while d <= max(today, switch - dt.timedelta(days=1)):
        if d < switch:
            pts.append((d, seed_map[d]))
        else:
            run += hits.get(d.isoformat(), 0) + (ahead if d == today else 0)
            pts.append((d, run))
        d += dt.timedelta(days=1)
    return pts, switch


def stars_series(dates, today):
    months = []
    y, m = today.year, today.month
    for _ in range(12):
        months.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    months.reverse()
    pts = []
    for (y, m) in months:
        end = dt.date(y + (m == 12), (m % 12) + 1, 1) - dt.timedelta(days=1)
        end = min(end, today)
        pts.append((dt.date(y, m, 1), sum(1 for s in dates if s <= end)))
    return pts


def cumulative(daily, today):
    if not daily:
        return []
    days = sorted(dt.date.fromisoformat(k) for k in daily)
    d, run, pts = days[0], 0, []
    while d <= max(today, days[-1]):
        run += daily.get(d.isoformat(), 0)
        pts.append((d, run))
        d += dt.timedelta(days=1)
    return pts


# ---------------------------------------------------------------- drawing

PW, PH, GAP, M = 400, 212, 20, 20
W, H = M * 2 + PW * 2 + GAP, M * 2 + PH * 2 + GAP + 22
PL, PR, PT, PB = 46, 18, 66, 36


def esc(s):
    return html.escape(str(s), quote=True)


def nice_top(v):
    if v < 10:
        return max(2, int(math.ceil(v / 2.0) * 2))
    exp = 10 ** int(math.floor(math.log10(v)))
    for m in (1, 2, 4, 5, 6, 8, 10):
        if v <= m * exp:
            return int(m * exp)
    return int(10 * exp)


def fmt(n):
    return f"{int(n):,}"


def time_ticks(d0, d1):
    span = (d1 - d0).days
    ticks = []
    if span <= 45:
        step = 7 if span >= 14 else max(1, span // 3 or 1)
        d = d0
        while d <= d1:
            ticks.append((d, d.strftime("%b ") + str(d.day)))
            d += dt.timedelta(days=step)
        if ticks and (d1 - ticks[-1][0]).days >= 3:
            ticks.append((d1, d1.strftime("%b ") + str(d1.day)))
    else:
        d = dt.date(d0.year, d0.month, 1)
        stride = 1 if span <= 190 else 2 if span <= 400 else 3
        n = 0
        while d <= d1:
            if d >= d0:
                if n % stride == 0:
                    ticks.append((d, d.strftime("%b")))
                n += 1
            d = dt.date(d.year + (d.month == 12), (d.month % 12) + 1, 1)
        if not ticks:
            ticks.append((d0, d0.strftime("%b ") + str(d0.day)))
    return ticks


def path_d(pts, step=False):
    out = []
    for i, (x, y) in enumerate(pts):
        if i == 0:
            out.append(f"M{x:.1f} {y:.1f}")
        elif step:
            out.append(f"H{x:.1f}V{y:.1f}")
        else:
            out.append(f"L{x:.1f} {y:.1f}")
    return "".join(out)


def panel(ox, oy, p, title, value, note, color, pts, *, axis="time", step=False, labels=None,
          dashed_until=None, marker=None, empty_text=None):
    """pts: list of (x_key, y). axis 'time' uses dates, 'index' uses positions with `labels`."""
    x0, x1 = ox + PL, ox + PW - PR
    y0, y1 = oy + PT, oy + PH - PB
    g = [f'<rect x="{ox}" y="{oy}" width="{PW}" height="{PH}" rx="8" fill="{p["card"]}" '
         f'stroke="{p["line"]}" stroke-width="1"/>',
         f'<text x="{ox + 16}" y="{oy + 28}" font-family="{HEAD}" font-size="15" fill="{p["ink"]}" '
         f'letter-spacing="0.5">{esc(title.upper())}</text>',
         f'<text x="{ox + PW - 16}" y="{oy + 32}" font-family="{HEAD}" font-size="26" '
         f'fill="{color}" text-anchor="end">{esc(value)}</text>',
         f'<text x="{ox + 16}" y="{oy + 47}" font-family="{MONO}" font-size="11" '
         f'fill="{p["sub"]}">{esc(note)}</text>']
    ymax = max([y for _, y in pts] + [1])
    top = nice_top(ymax)
    ticks = [0, top // 2, top] if top % 2 == 0 else [0, top]
    for t in ticks:
        gy = y1 - (y1 - y0) * t / top
        g.append(f'<line x1="{x0}" y1="{gy:.1f}" x2="{x1}" y2="{gy:.1f}" stroke="{p["grid"]}" stroke-width="1"/>')
        g.append(f'<text x="{x0 - 6}" y="{gy + 4:.1f}" font-family="{MONO}" font-size="11" '
                 f'fill="{p["sub"]}" text-anchor="end">{fmt(t)}</text>')
    if not pts:
        g.append(f'<text x="{(x0 + x1) / 2:.1f}" y="{(y0 + y1) / 2:.1f}" font-family="{MONO}" font-size="11" '
                 f'fill="{p["sub"]}" text-anchor="middle">{esc(empty_text or "no data yet")}</text>')
        return "".join(g)
    if axis == "time":
        d0, d1 = pts[0][0], pts[-1][0]
        span = max((d1 - d0).days, 1)

        def X(k):
            return x0 + (x1 - x0) * ((k - d0).days / span if d1 != d0 else 0)
        xt = [(X(d), lab) for d, lab in time_ticks(d0, d1)]
        if d0 == d1:
            xt = [(x0, d0.strftime("%b ") + str(d0.day))]
    else:
        n = max(len(pts) - 1, 1)

        def X(k):
            return x0 + (x1 - x0) * k / n
        xt = [(X(i), lab) for i, lab in enumerate(labels or [])]
    for xx, lab in xt:
        last = xx >= x1 - 2 and len(lab) > 3
        g.append(f'<text x="{xx + (6 if last else 0):.1f}" y="{oy + PH - 14}" font-family="{MONO}" '
                 f'font-size="11" fill="{p["sub"]}" text-anchor="{"end" if last else "middle"}">'
                 f'{esc(lab)}</text>')
    xy = [(X(k), y1 - (y1 - y0) * v / top) for k, v in pts]
    if len(xy) == 1:
        xy = [(x0, xy[0][1]), (x0, xy[0][1])]
    area = path_d(xy, step) + f"L{xy[-1][0]:.1f} {y1}L{xy[0][0]:.1f} {y1}Z"
    g.append(f'<path d="{area}" fill="{color}" fill-opacity="0.10"/>')
    if dashed_until is not None and 0 < dashed_until < len(xy) - 1:
        a, b = xy[:dashed_until + 1], xy[dashed_until:]
        g.append(f'<path d="{path_d(a, step)}" fill="none" stroke="{color}" stroke-opacity="0.6" '
                 f'stroke-width="2" stroke-dasharray="5 4" stroke-linejoin="round"/>')
        g.append(f'<path d="{path_d(b, step)}" fill="none" stroke="{color}" stroke-width="2" '
                 f'stroke-linejoin="round" stroke-linecap="round"/>')
        mx = xy[dashed_until][0]
        g.append(f'<line x1="{mx:.1f}" y1="{y0}" x2="{mx:.1f}" y2="{y1}" stroke="{p["sub"]}" '
                 f'stroke-width="1" stroke-dasharray="2 3"/>')
    elif dashed_until is not None and dashed_until >= len(xy) - 1:
        g.append(f'<path d="{path_d(xy, step)}" fill="none" stroke="{color}" stroke-opacity="0.6" '
                 f'stroke-width="2" stroke-dasharray="5 4" stroke-linejoin="round"/>')
    else:
        g.append(f'<path d="{path_d(xy, step)}" fill="none" stroke="{color}" stroke-width="2" '
                 f'stroke-linejoin="round" stroke-linecap="round"/>')
    ex, ey = xy[-1]
    g.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="4.5" fill="{color}" stroke="{p["card"]}" stroke-width="2"/>')
    if empty_text:
        g.append(f'<text x="{x1}" y="{y1 - 8}" font-family="{MONO}" font-size="11" fill="{p["sub"]}" '
                 f'text-anchor="end">{esc(empty_text)}</text>')
    return "".join(g)


def render(name, data, today):
    p = PALETTES[name]
    ox = [M, M + PW + GAP]
    oy = [M, M + PH + GAP]
    views, switch, vstart = data["views"], data["switch"], data["views_started"]
    est_idx = (switch - views[0][0]).days - 1
    vnote = (f"estimated {views[0][0].strftime('%b')} {views[0][0].day}-{(switch - dt.timedelta(days=1)).day}"
             f", all repos counted from {switch.strftime('%b')} {switch.day}")
    cl, dl, st = data["clones"], data["downloads"], data["stars"]
    parts = [
        panel(ox[0], oy[0], p, "Repo views", fmt(views[-1][1]), vnote, p["views"], views,
              dashed_until=est_idx),
        panel(ox[1], oy[0], p, "GitHub stars", fmt(st[-1][1]),
              "all repos, exact star dates" if data["star_mode"] == "timestamps"
              else "all repos, saved star dates + public count",
              p["stars"], [(i, v) for i, (_, v) in enumerate(st)], axis="index", step=True,
              labels=[d.strftime("%b") for d, _ in st]),
        panel(ox[0], oy[1], p, "Clones", fmt(cl[-1][1]) if cl else "-", data["clones_note"],
              p["clones"], cl, empty_text=None if cl else "needs STATS_TOKEN"),
        panel(ox[1], oy[1], p, "Downloads", fmt(dl[-1][1]) if dl else "-", data["dl_note"],
              p["dl"], dl, dashed_until=data["dl_est_idx"],
              empty_text=(f"first snapshot {dl[0][0].strftime('%b')} {dl[0][0].day}"
                          if len(dl) == 1 else None)),
    ]
    foot = (f"updated {today.isoformat()} UTC  |  counts are page loads and downloads, "
            f"not people; they include my own")
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
        f'role="img" aria-label="Repo views, GitHub stars, clones and release downloads, running totals">',
        f"<!-- {CREDIT} -->",
        "<title>Repo views, GitHub stars, clones and release downloads</title>",
        f"<desc>Four running-total charts. Repo views {fmt(views[-1][1])}, stars {fmt(data['stars'][-1][1])}, "
        f"clones {fmt(cl[-1][1]) if cl else 'not available yet'}, release downloads "
        f"{fmt(dl[-1][1]) if dl else 'not available yet'}. Updated {today.isoformat()}.</desc>",
        f'<rect width="{W}" height="{H}" fill="{p["bg"]}"/>',
        *parts,
        f'<text x="{W / 2}" y="{H - 8}" font-family="{MONO}" font-size="11" fill="{p["sub"]}" '
        f'text-anchor="middle">{esc(foot)}</text>',
        "</svg>",
    ]
    return "\n".join(svg) + "\n"


# ---------------------------------------------------------------- main

def run(today=None, token=None, stats_token=None, out_dir=HERE):
    today = today or dt.datetime.now(dt.timezone.utc).date()
    token = os.environ.get("GH_TOKEN", "") if token is None else token
    stats_token = os.environ.get("STATS_TOKEN", "") if stats_token is None else stats_token
    seed = read_seed(os.path.join(out_dir, "views_seed.csv"))
    token = stats_token or token  # a personal token reads other repos; the workflow token may not
    repos, counts, created = list_repos(token)
    if not repos:
        raise Fatal("no repos listed")
    hits_path = os.path.join(out_dir, "views_daily.json")
    try:
        hits, started, missing = hits_daily(repos)
        hits_fresh = True
    except Fatal as e:
        cache = read_hits_cache(hits_path)
        if cache is None or (today - cache[0]).days > 2:
            raise Fatal(f"hits.sh unavailable and no recent saved copy ({e})")
        print(f"::warning::hits.sh unavailable ({e}); using saved daily views from {cache[0]}")
        _, hits, started = cache
        missing, hits_fresh = [], False
    stale = [r for r in missing if created.get(r) is None or (today - created[r]).days > 7]
    if stale:
        print(f"::warning::no view counter yet (README pixel missing or never opened): {', '.join(stale)}")
    stars_path = os.path.join(out_dir, "stars_saved.csv")
    star_map, star_mode = resolve_stars(repos, counts, read_stars(stars_path), token, today)
    stars = [d for ds in star_map.values() for d in ds]
    dl_total = downloads_total(repos, token)

    clones_path = os.path.join(out_dir, "clones.csv")
    dl_path = os.path.join(out_dir, "downloads.csv")
    clones = read_kv(clones_path)
    rc, clones_note = 0, "GitHub traffic, includes my own clones"
    if stats_token:
        try:
            fresh = clones_daily(repos, stats_token)
            clones.update(fresh)
        except TokenRejected:
            rc = 3
            clones_note = "token rejected or expired, showing saved data"
        except Fatal:
            raise
    else:
        clones_note = "needs STATS_TOKEN, showing saved data" if clones else "needs STATS_TOKEN"
    downloads = read_kv(dl_path)
    downloads[today.isoformat()] = dl_total

    vpts, switch = views_series(seed, hits, today)
    dl_seed = read_dl_seed(os.path.join(out_dir, "downloads_seed.csv"))
    dl_pts, dl_switch = downloads_series(dl_seed, downloads, today)
    if dl_switch:
        a, b = dl_seed[0][0], dl_switch - dt.timedelta(days=1)
        dl_note = (f"estimated {a.strftime('%b')} {a.day} to {b.strftime('%b')} {b.day}, "
                   f"measured from {dl_switch.strftime('%b')} {dl_switch.day}")
        dl_idx = (dl_switch - a).days - 1
    else:
        dl_note, dl_idx = "release downloads, daily snapshot", None
    data = dict(
        views=vpts, switch=switch, views_started=started,
        stars=stars_series(stars, today), star_mode=star_mode,
        clones=cumulative(clones, today) if clones else [],
        clones_note=clones_note,
        downloads=dl_pts, dl_note=dl_note, dl_est_idx=dl_idx,
    )
    outputs = {f"charts-{n}.svg": render(n, data, today) for n in ("dark", "light")}
    # everything rendered: only now touch the files
    write_stars(stars_path, star_map)
    if hits_fresh:
        write_hits_cache(hits_path, today, hits, started)
    if clones:
        write_kv(clones_path, "clones", clones)
    write_kv(dl_path, "downloads", downloads)
    for name, text in outputs.items():
        tmp = os.path.join(out_dir, name + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, os.path.join(out_dir, name))
    print(f"views {vpts[-1][1]} (counters started {started}/{len(repos)}), stars {len(stars)}, "
          f"downloads {dl_total}, clones days {len(clones)}, star source {star_mode}")
    return rc


if __name__ == "__main__":
    try:
        sys.exit(run())
    except Fatal as e:
        print(f"::error::{e}")
        sys.exit(1)
