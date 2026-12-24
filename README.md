# phiti

**[jeisey.github.io/phiti](https://jeisey.github.io/phiti/)**: a decade of Philadelphia graffiti, seen through the photos people sent to 311 asking the city to paint over it.

*phiti* is "Philadelphia" plus "graffiti". It sounds like **fee**-TEE.

## What you can do

| View | What it is |
|---|---|
| **Wall** | Every photo in one endless mosaic. Filter by neighborhood, address, dates, writer, style, or whether it is still up. |
| **Map** | Every photo as a dot. Replay the years, switch to heat or neighborhoods, or zoom in until the dots become the photos. |
| **Writers** | Names read off the walls by software, ranked by All-City score. Each writer gets a page: where they get up, when, and alongside whom. |
| **Trends** | How long graffiti lasts, which walls keep getting hit, when people report it, which neighborhoods are heating up. Charts follow your filters. |
| **Blackbook** | Photos you save, kept in your browser. |

The black drips under the header are reports per month. Drag across them to choose dates.

Every view, filter and photo has its own link. Shortcuts: `/` search, `R` random photo, `←` `→` previous and next, `S` save, `space` slideshow.

## How it works

No server and no build step. GitHub Pages serves plain files; scheduled GitHub Actions keep them fresh.

```
City 311 API ─ingest─▶ data/requests/*.csv ─┐
                                            ├─build─▶ site-data/*.json ─▶ index.html + assets/app
311 photos ───scan───▶ data/vision/ ────────┘
```

* [`docs/DATA_CONTRACT.md`](docs/DATA_CONTRACT.md): every file and field, and the rules they follow.
* [`pipeline/`](pipeline/): ingest, cleaning, data-quality gates, site payload.
* [`pipeline/vision/`](pipeline/vision/): reads names off photos and groups them into writers.
* [`assets/app/`](assets/app/): the site, as plain ES modules.

### Run it locally

```bash
python3 -m http.server 8000
```

Then open <http://localhost:8000>.

### Refresh the data

```bash
pip install -r pipeline/requirements.txt
```

```bash
python -m pipeline all
```

Add `--full` to re-pull the city's whole history instead of only what changed. The run checks the data before it builds the site and stops if something is wrong, for example if the city has published nothing for weeks. `python -m pipeline all --allow-stale` builds anyway.

Only requests with a photo are kept. From March to November 2026 the city published almost none, in any 311 category, so those months are nearly empty here although people kept reporting graffiti.

## About the writer names

Software reads the names, so some are wrong and many tags are not readable at all. phiti groups *names painted on walls*. It does not identify people, and it scrubs phone numbers, plates and slurs from anything it reads. To fix or remove a name, open an issue or edit `data/vision/overrides.csv`.

## Credits

* Design and development: Jesse and Daniel, from a Friday-night mini-hackathon.
* Records and photos: [Philly311](https://www.opendataphilly.org/datasets/311-service-and-information-requests/) via OpenDataPhilly.
* Neighborhood boundaries: Abaca Labs, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
* Map: [MapLibre GL JS](https://maplibre.org/) with [OpenStreetMap](https://www.openstreetmap.org/copyright) tiles.
* Type: Six Caps, Sedgwick Ave Display and Public Sans, all under the SIL Open Font License.
