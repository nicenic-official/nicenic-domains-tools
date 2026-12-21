# Measuring crawler traffic and latency in Nginx access logs

Which five minutes would you investigate first, the ones with 2,400 crawler requests or the ones with 600? This lab gives you both windows, a separate page to measure and a small counterexample you can change. The dataset is synthetic. You can run the first part offline with Python 3.9 or later.

In this example, search results use the Nginx response cache. The catalog is generated on demand and shares the same application pool. A request belongs to the search group if its User-Agent matches a simple crawler pattern and its original path is `/search`. The comparison group is everything outside that pattern requesting exactly `/catalog`. Both groups use GET. The second group can still contain automation.

## 1. Generate four windows of access logs

Save as `sample.py`. Each five-minute window contains 400 catalog requests. The fixture varies search volume, cache misses, catalog latency and errors independently. Use the fixture to check the analysis itself.

```python
from datetime import datetime, timezone
import json

start = int(datetime(2026, 12, 1, 10, tzinfo=timezone.utc).timestamp())
for i, (bots, misses, p95, errors) in enumerate([
    (120, 20, 180, 0), (2400, 24, 185, 0),
    (600, 480, 920, 8), (130, 21, 190, 1)
]):
    def emit(j, total, group, route, code, ms, cache, upstream):
        end = start + i * 300 + 1 + 298 * j / total
        print(json.dumps(dict(ts=f"{end:.3f}", group=group,
              route=route, method="GET", status=str(code),
              rt=f"{ms/1000:.3f}", urt=upstream, cache=cache)))
    for j in range(bots):
        miss = j * misses // bots != (j + 1) * misses // bots
        emit(j, bots, "suspect", "search", 200, 350 if miss else 8,
             "MISS" if miss else "HIT", "0.330" if miss else "-")
    for j in range(400):
        err = j < errors
        rank = ((j - errors) * 37) % (400 - errors)
        ms = 2500 if err else (90 if rank < 340 else p95)
        emit(j, 400, "rest", "catalog", 504 if err else 200,
             ms, "-", f"{(ms-30)/1000:.3f}")
```

## 2. Calculate two percentiles and keep their denominators

Save as `crawl.py`. Each output row starts at a five-minute UTC boundary. The program expects a complete JSON object per line in the format below and fails on malformed input. Use a bounded log extract because it retains the timing samples in memory.

```python
from collections import defaultdict
from datetime import datetime, timezone
import json, math, re, sys

def p95(values):
    if not values:
        return "-"
    return str(sorted(values)[math.ceil(0.95 * len(values)) - 1])

def window():
    return dict(bot=0, miss=0, n=0, errors=0, abort=0, rt=[], urt=[])

bins = defaultdict(window)
for line in sys.stdin:
    r = json.loads(line)
    if r["method"] != "GET":
        continue
    t = int(float(r["ts"])) // 300 * 300
    b = bins[t]
    pair = r["group"], r["route"]
    if pair == ("suspect", "search"):
        b["bot"] += 1
        b["miss"] += r["cache"] == "MISS"
    if pair != ("rest", "catalog"):
        continue
    b["n"] += 1
    code = int(r["status"])
    b["errors"] += 500 <= code < 600
    b["abort"] += code == 499
    if code == 200:
        b["rt"].append(round(1000 * float(r["rt"])))
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", r["urt"]):
            b["urt"].append(round(1000 * float(r["urt"])))

print("UTC              bot miss   n  ok rt95   u urt95 5xx 499")
for t, b in sorted(bins.items()):
    stamp = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M")
    print(stamp, f"{b['bot']:4} {b['miss']:4} {b['n']:3}",
          f"{len(b['rt']):3} {p95(b['rt']):>4}",
          f"{len(b['urt']):3} {p95(b['urt']):>5}",
          f"{b['errors']:3} {b['abort']:3}")
```

Run both commands in a fresh directory.

```sh
python3 sample.py > sample.jsonl
python3 crawl.py < sample.jsonl
```

Expected output in milliseconds for both timing columns.

```text
UTC              bot miss   n  ok rt95   u urt95 5xx 499
2026-12-01 10:00  120   20 400 400  180 400   150   0   0
2026-12-01 10:05 2400   24 400 400  185 400   155   0   0
2026-12-01 10:10  600  480 400 392  920 392   890   8   0
2026-12-01 10:15  130   21 400 399  190 399   160   1   0
```

- `bot` counts matching search requests. `miss` counts the subset with an explicit Nginx cache status of `MISS`. The fixture uses only `HIT` and `MISS` for search. In live traffic, count `BYPASS`, `EXPIRED` and other states separately.
- `n` counts all comparison requests. `ok` counts their HTTP 200 responses. `rt95` is the nearest-rank 95th percentile of `$request_time` for those successes.
- `u` counts the successes with exactly one numeric `$upstream_response_time`. `urt95` uses just those samples. Missing timings and multiple upstream attempts stay out of this percentile. Look at those requests separately when `u` is much smaller than `ok`.
- `5xx` and `499` count comparison responses in those categories. Divide each by `n` for its rate when `n` is positive. A dash in a timing column means there were no usable samples.

At 10:10 the 95th percentile comes from the 373rd fastest of 392 successful catalog requests. Eight additional requests failed, so the error rate was 8/400, or 2%. Reporting the successful timings alone would hide those eight requests.

## 3. Log the same fields on one virtual host

The default [combined format](https://nginx.org/en/docs/http/ngx_http_log_module.html) omits duration. To collect new observations, put these definitions inside `http`. Adjust the two route patterns to your application. The map classifies the original URI before we discard the search terms. The diagnostic log contains no raw URL, client address, User-Agent or cookies.

```nginx
map $http_user_agent $crawl_group {
    default                   rest;
    ~*(bot|crawler|spider)    suspect;
}

map $request_uri $crawl_route {
    default               other;
    ~^/search([?]|$)      search;
    ~^/catalog$           catalog;
}

log_format crawl_json escape=json
    '{"ts":"$msec","group":"$crawl_group","route":"$crawl_route",'
    '"method":"$request_method","status":"$status",'
    '"rt":"$request_time","urt":"$upstream_response_time",'
    '"cache":"$upstream_cache_status"}';
```

Add the next line alongside the active access log for that site. If the existing log is inherited, preserve its directive at the new level as well. Check for locations that override logging, especially after internal redirects.

```nginx
access_log /var/log/nginx/crawl.jsonl crawl_json;
```

Validate with `nginx -t` and use your usual reload process. Check that both the usual log and the diagnostic log receive entries. In a test environment, try these cases before collecting a full window.

| Method and target | User-Agent | Expected group | Expected route |
| --- | --- | --- | --- |
| GET /search?q=red | ExampleBot/1.0 | suspect | search |
| GET /searching | ExampleBot/1.0 | suspect | other |
| GET /catalog | ExampleBrowser/1.0 | rest | catalog |
| GET /catalog?page=2 | ExampleBrowser/1.0 | rest | other |
| HEAD /catalog | ExampleBrowser/1.0 | rest | catalog, excluded by the script |

Remove the extra log after the observation or configure rotation and retention. If a CDN serves the site, its cache hits may never reach this log.

## 4. Try to disprove the explanation

The largest burst has only 24 search misses. Five minutes later the smaller burst has 480 misses, and catalog p95 rises from 185 to 920 ms. In this fixture all successful catalog requests have one upstream timing, which rises at the tail as well. Nginx reports elapsed time here. The upstream can spend much of those 890 ms waiting for a database connection.

Change `(600, 480, 920, 8)` to `(600, 480, 185, 0)` and run the two commands again. The search miss count stays at 480 while the catalog recovers. A rule that fires on cache misses alone would flag both runs.

On a live system, check whether database connection waits or application queues grew before the slowdown. Look for a deployment or cache purge at the same time. If you control the crawl job, reduce its concurrency for a comparable interval and measure the catalog again. A repeated fall in queue time and catalog latency under comparable demand is much stronger evidence than a match between two peaks.

[Log module](https://nginx.org/en/docs/http/ngx_http_log_module.html) · [Map module](https://nginx.org/en/docs/http/ngx_http_map_module.html) · [Upstream timing and multiple attempts](https://nginx.org/en/docs/http/ngx_http_upstream_module.html#var_upstream_response_time)
