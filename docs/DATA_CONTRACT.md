# phiti data contract (v1)

One contract, three producers/consumers: `pipeline/` (data engineering), `pipeline/vision/`
(image scanning + grouping the names it detects) and the static site (`index.html`, `assets/`).
Change this file first, then the code.

```
City 311 API ──ingest──▶ data/requests/YYYY.csv ──┐
NOAA ─────────weather──▶ data/weather/daily.csv ──┤
Census Bureau ─census──▶ data/ref/neighborhood_stats.csv
                                                  ├─build──▶ site-data/   (what the browser loads)
Photos ──scan──▶ data/vision/scan/YYYY.jsonl ─────┤
                 data/vision/emb/YYYY.npz    ─────┤
  attribute ──▶  data/vision/writers.json ────────┤
Published stories ─────▶ data/lore/ ──────────────┤
Takedowns ─────────────▶ data/takedowns.csv ──────┘
```

A `writer` below is a group of matching names, not a person. The site calls it a tag, and what it counts observations.

## 1. Canonical requests: `data/requests/YYYY.csv`

UTF-8, partitioned by local (America/New_York) request year, sorted by `(requested_at, request_id)`.
Partitioning keeps weekly git diffs tiny (only recent years change).

| column | type | rule |
|---|---|---|
| request_id | int | 311 `service_request_id`. **Primary key**, globally unique across partitions |
| cartodb_id | int | upstream row id, informational only (it is *not* stable upstream) |
| status | `open` \| `closed` | |
| outcome | string | upstream `status_notes`, empty if null or while the request is open |
| requested_at | ISO-8601 with offset | true instant |
| closed_at | ISO-8601 with offset, or empty | empty when open **or** when closed but the city published no date |
| updated_at | ISO-8601 with offset, or empty | |
| expected_at | ISO-8601 with offset, or empty | the city's SLA target |
| days_to_close | float (2 dp) or empty | from `closed_at` when it is real. When `closed_at` is empty but the city's own export gave the duration in whole days, that whole number (rounded down). NEVER imputed from today's date |
| address | string | trimmed, whitespace collapsed |
| zipcode | 5-digit string or empty | repaired, never truncated |
| neighborhood | string or empty | point-in-polygon against `data/ref/neighborhoods.geojson` |
| area | string | from zipcode via `data/ref/zip_area.csv`; `Unknown` if none |
| lat, lon | float (6 dp) or empty | empty when missing or outside Philadelphia |
| media_key | string | see below. Required, and permanent: once held it is never replaced, whatever upstream links to later |
| photo_group | int | request_id of the first request that used this same photo (self if unique) |

`media_key`: for `https://d17aqltn7cihbm.cloudfront.net/uploads/large_<32 hex>` it is the 32 hex chars.
For `https://d21tc4b3k3r3vo.cloudfront.net/uploads/27412/requests/<file>` it is `s:<file>`.
Any other URL is `u:<full url>`. New requests are only taken if the photo is on a host in `PHOTO_HOSTS`
(`pipeline/config.py`); the others are counted and reported by every run.

Updates never lose ground: an upstream row with an older `updated_at` than ours is ignored, a blank never
erases a held value, and a closed request only reopens if upstream says when. Requests that vanish
upstream stay.

`data/ingest_state.json`: `source`, `rows`, `data_as_of` (last run that changed the data), `last_checked`
(renewed at least every 20 days by successful runs) and `last_failed` (the same for failing ones).

### Weather: `data/weather/daily.csv`

One row per calendar day from 2014-01-01, sorted by `date`, which is the **primary key** and joins to the local date
of `requested_at`. Source: NOAA GHCN-Daily, station `USW00013739` (Philadelphia International Airport), read from
NOAA's public bucket. No key needed. `python -m pipeline weather` reads the whole history every time.

| column | type | rule |
|---|---|---|
| date | YYYY-MM-DD | local calendar day |
| high_f, low_f | whole °F or empty | NOAA stores tenths of °C converted from whole °F, so rounding gives back what was reported |
| precip_in | inches (2 dp) or empty | rain and melted snow. A trace counts as 0 |
| snow_in, snow_depth_in | inches (1 dp) or empty | new snow that day, and snow on the ground |
| wind_mph, gust_mph | mph (1 dp, whole) or empty | the day's average, and its fastest 5 seconds |

Values that NOAA flags as failing its own quality checks, or outside the believable range in `weather.FIELDS`, are left
empty and counted. A value we hold is never erased by a blank. A file that covers under 95% of the days we hold, or
changes over 5% of them, stops the run before anything is written. NOAA's copy trails by a few weeks.

### Neighborhood figures: `data/ref/neighborhood_stats.csv`

One row per name in `data/ref/neighborhoods.geojson` (the **primary key**, same spelling as `neighborhood` above).
Source: the Census Bureau's American Community Survey, 5-year tables, from its plain summary files. No key needed.
`python -m pipeline census` takes the newest release, `--year 2024` a given one.

| column | type | rule |
|---|---|---|
| neighborhood | string | |
| period | `2020-2024` | the five years surveyed. One period for the whole file |
| residents, households | int | |
| density | int | residents per square mile |
| median_income | int or empty | dollars a year per household, worked out from the income brackets. 200000 means that or more |
| poverty_pct | 0–100 (1 dp) or empty | residents below the poverty line |
| renter_pct, vacant_pct | 0–100 (1 dp) or empty | of occupied homes, of all homes |
| degree_pct | 0–100 (1 dp) or empty | bachelor's degree or more, of residents aged 25 and over |
| age_18_34_pct | 0–100 (1 dp) or empty | |
| white_pct, black_pct, hispanic_pct, asian_pct | 0–100 (1 dp) or empty | of residents. Hispanic residents of any race count only as Hispanic. Not in the site payload |

The Census publishes tracts, and neighborhoods cross tract lines. Each tract is shared out by where its people live, using
`data/ref/tract_neighborhoods.csv` (`tract,neighborhood,residents_2020,homes_2020`: the 2020 Census counted block by
block). Counts are shared out and added up first, and percentages and medians worked out after. Shares and medians are
empty below 1,000 residents or 400 households: parks, the airport, rail yards.

These are estimates from a survey, for one period. The site uses them for every year of photos.

### Takedowns: `data/takedowns.csv`

Columns `request_id,note`, kept by hand. The build leaves out every request that used the photo of a listed one, so
it is missing from everything in `site-data/`. An unknown number stops the build.

## 2. Vision scan: `data/vision/scan/YYYY.jsonl`

One JSON object per line per distinct `media_key` (partitioned by the year of its photo_group
request), sorted by `k`. Append/replace only: a key is re-scanned only when `mv` changes.

```json
{"k":"<media_key>","st":"ok|gone|error","mv":"1","w":1024,"h":768,
 "ph":"<16 hex dhash>",
 "reads":[{"t":"RAW TEXT","c":0.83,"b":[x,y,w,h]}],
 "th":{"tag":0.71,"brick":0.55}, "q":0.42}
```

`b` is normalised 0–1. `th` holds theme scores (ids from the taxonomy in §4), `q` is 0–1 visual
interest ("not junk"). `th`/`q` are absent if the image model was not available for that run.

Optional keys, which consumers may ignore: a read may carry `"a":[["OTHER READING",0.31],…]`, the
runners-up when several readings of the same lettering disagreed, and `"g":0.93`, how much its lettering
looks painted (1) rather than printed (0), when the image model was available; `gone` and `error` rows may carry
`er` (cause) and `error` rows `tr` (tries so far).

These files are public too, so personal data and slurs (§5) are cut from `t` and `a` at scan time.
`[]` in `t` marks where something was cut.

`data/vision/emb/YYYY.npz`: `keys` (unicode array) and `vecs` (int8, n×96) for similarity.

`data/vision/projection.npz` (the fixed projection down to 96 dimensions) and
`data/vision/calibration.json` (how match scores become the confidence in §3, fitted on hand-checked
photos) are model settings, not site data.

`data/vision/overrides.csv` (human curation; columns `action,name,target,note`):
`merge` (name → target), `rename`, `reject` (never show as a writer), `split`.

## 3. Attribution: `data/vision/writers.json`

```json
{"v":1,"generated":"…","coverage":{"photos":0,"scanned":0,"gone":0,"readable":0,"attributed":0},
 "writers":[{"slug":"rezo","name":"REZO","variants":[["REZ0",4]],"hits":[["<media_key>",0.92,[x,y,w,h]]]}]}
```
`"hidden":["REZO","REZOE"]` (optional) lists every spelling, in `safety.canon` form, that attribution
tied to a name rejected in overrides.csv. The build passes them to `safety.scrub` with the rejected names
themselves, so a removed name cannot be found through a misreading. It never reaches `site-data/`.

Hit confidence ≥ 0.75 is shown as "read", 0.5–0.75 as "likely". Below 0.5 is dropped.

## 4. Site payload: `site-data/`

Everything the browser loads. Minified JSON (GitHub Pages gzips it). All integers unless noted.

### `manifest.json`
```json
{"v":1,"generated":"ISO","data_through":"ISO of the newest request",
 "years":[{"y":2014,"n":250,"requests":"requests/2014.json?h=<hash8>","vision":"vision/2014.json?h=…","similar":"similar/2014.json?h=…"}],
 "total":0,"photos":0,"open":0,"closed":0,"closed_undated":0,"median_days":4.1,
 "zips":["19102",…],"areas":["Center City",…],"zip_area":[0,…],
 "hoods":["Bella Vista",…],"outcomes":["","Issue Resolved",…],
 "themes":[{"id":"tag","label":"Tag","group":"style"},…],
 "coverage":{…as writers.json…},"files":{"writers":"writers.json?h=…","neighborhoods":"neighborhoods.json?h=…",
  "weather":"weather.json?h=…","hood_stats":"hood_stats.json?h=…"},
 "quality":{"checks":[{"name":"…","ok":true,"severity":"error|warn","detail":"…"}]}}
```
`vision`/`similar` are omitted for a year with nothing scanned, and `files.weather`/`files.hood_stats` when their CSV
is missing: the site then leaves those charts out. `?h=` is a content hash for cache busting.

### `requests/YYYY.json`: columnar, row order = canonical CSV order
| key | meaning |
|---|---|
| n | row count |
| id | request_id, delta-encoded (first absolute, then signed differences) |
| t | local wall-clock minutes since 2014-01-01T00:00 America/New_York, delta-encoded |
| c | tenths of days to close; `-1` still open; `-2` closed, duration unknown. A duration known only to the whole day gets +4, so averages are not biased low while one ticket still reads as that day |
| o | outcome index · z zip index (-1 none) · h neighborhood index (-1 none) |
| addr / a | address dictionary for this shard / index into it |
| y / x | lat/lon as `round((lat-39.8)*1e5)` / `round((lon+75.3)*1e5)`; `-1` when missing |
| m | media: 22-char base64url of the 16-byte hash, or the raw `s:`/`u:` key |
| g | sparse list of `[row, first_request_id]` for rows re-using an earlier photo |

### `vision/YYYY.json`: aligned to the same rows
| key | meaning |
|---|---|
| s | string of n digits: `0` not scanned, `1` scanned, `2` photo gone |
| q | string of n base-36 digits… `-` if unknown, else interest 0–z (0–35) |
| w | flat triples `[row, writerIdx, confPct, …]`, sorted by row |
| b | flat quads `[x, y, w, h, …]` in thousandths of the photo, one per `w` triple in the same order: where the name was read |
| k | flat pairs `[row, themeMask, …]` (bit i = manifest.themes[i], ≤ 31 themes) |
| r | flat pairs `[row, "words read off the wall", …]`, scrubbed (§5), lower case |

### `writers.json`
```json
{"v":1,"writers":[{"slug":"rezo","name":"REZO","rank":1,"score":87.2,
 "parts":{"ups":0.9,"spread":0.8,"run":0.95,"fresh":0.4},
 "n":120,"first":"2016-03-02","last":"2025-11-10","months":44,
 "years":[0,0,3,…one per manifest year],"hoods":[[hoodIdx,n],…top 8],
 "variants":["REZ0"],"with":[[writerIdx,n],…top 6],
 "top":[[year,row],…up to 12 best photos]}]}
```
Array order = writerIdx = rank order.

A writer whose name is in `data/lore/` also has `lore`:
```json
{"story":"…","sources":[{"t":"Streets Dept","u":"https://…","y":"2018"}],
 "meaning":{"kind":"firsthand|reported|motif|community","text":"…","src":[1]},"aka":["Kaddy"]}
```
`meaning`, `aka` and a source's `y` (year, where the address gives it) are left out when unknown. `src` counts
from 1 into `sources`. Names are compared without case, spaces and punctuation; look-alike spellings never
match. `data/lore/matches.csv` (`writer,entry,note`) overrides that by hand, with an empty `entry` meaning "somebody else".

**All-City score** (0–100) = `100 * (0.45*ups + 0.25*spread + 0.20*run + 0.10*fresh)`, where
ups = log(1+n)/log(1+max n), spread = log(1+hoods)/log(1+max hoods), run = active months / max active
months, fresh = exp(-days since last hit / 365) measured against `data_through`.

### `similar/YYYY.json`
`{"n":…, "s":[[row,[year,row],[year,row]…up to 8],…]}`, visually nearest photos, excluding same photo_group.

### `neighborhoods.json`
GeoJSON FeatureCollection, simplified, 5 dp, property `i` = index in manifest.hoods, `name`.

### `weather.json`
`{"v":1,"n":…,"station":"USW00013739","hi":[…],"lo":[…],"rain":[…],"snow":[…],"gust":[…]}`: one entry per day, where
position 0 is 2014-01-01, the day zero of `t` in `requests/`. `hi`/`lo` in °F, `rain` in hundredths of an inch, `snow` in
tenths of an inch, `gust` in mph. `null` when unknown. Loaded only by the Trends page.

### `hood_stats.json`
`{"v":1,"period":"2020-2024","residents":[…],"density":[…],"income":[…],"poverty":[…],"renters":[…],"vacant":[…],"degree":[…],"young":[…]}`:
one entry per name in `manifest.hoods`, in that order, as whole numbers. `null` where too few people live to say.
Loaded only by the Trends page.

## 5. Privacy and safety rules (enforced in code, tested)

* phiti attributes *names painted on walls*, never people. No linking to accounts or identities.
* Text that looks like a phone number, email, URL, licence plate or street-number address is scrubbed from `r`.
* Slurs and hate terms never become writers and are scrubbed from `r`.
* Common signage ("NO PARKING", "FOR RENT", business names on awnings) is not a writer.
* `reject` in overrides.csv removes a name everywhere on the next build, and `data/takedowns.csv` a photo.
