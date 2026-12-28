# phiti vision

Scans the 311 photos for the names written on the walls, credits each name to a writer, and tags
every photo with themes and an interest score. File formats are fixed by
[`docs/DATA_CONTRACT.md`](../../docs/DATA_CONTRACT.md) sections 2, 3 and 5.

```
photos ──scan──▶ .scan/shard-*.jsonl ──merge──▶ data/vision/scan/YYYY.jsonl, emb/YYYY.npz
                                                     │
                       overrides.csv ──▶ attribute ──┴▶ data/vision/writers.json ──▶ python -m pipeline build
```

## Run it

```sh
pip install -r pipeline/requirements.txt -r pipeline/vision/requirements.txt

python -m pipeline.vision.scan --plan                              # how much is left
python -m pipeline.vision.scan --limit 600 --sample stratified --cache-dir ~/phiti-photos
python -m pipeline.vision.merge .scan
python -m pipeline.vision.attribute --report 40                    # and the 40 biggest near-misses
python -m pipeline build
```

`scan` can be stopped and restarted at any point; it continues where it left off. The full pass runs
on GitHub: **Actions → Scan images → Run workflow**. After that it runs every Monday, Wednesday and Friday for new photos only.

**When a photo host refuses GitHub.** Since December 2026 the city's new photos are on
`d290exp2w7b7sm.cloudfront.net`. It answers some machines with 403 "Request blocked", going by their network
address alone: of 10 GitHub machines whose address was looked up, the 2 on Amazon's network got every photo and the
8 on other networks got none. A browser's User-Agent made no difference on any machine, so the scanner keeps its own.
That fits Amazon's ready-made firewall rule against hosting companies, which leaves out Amazon itself.

So the scan runs three times a week and expects to be refused. It stops asking the host after 5 refusals in a row,
tries each photo once through the public image cache [wsrv.nl](https://wsrv.nl) (about half get through), and leaves
the rest for the next run with all their tries. wsrv.nl saves the picture again, which changes a word here and there:
on 120 photos re-saved the same way, 13 of 205 words were lost and 12 gained, and no writer's name changed. To clear a
backlog by hand, run the commands above on a computer that can open the photos and commit `data/vision` and `site-data`.
To try things without touching the real data, point `PHITI_DATA_DIR` at a copy of `data/`; the built site
then lands in `site-data` inside that folder.

| file | does |
|---|---|
| `scan.py` | picks photos, downloads politely, runs the analysis in crash-proof child processes |
| `imaging.py` | turns untrusted bytes into an upright picture; perceptual hash |
| `ocr.py` | finds and reads words |
| `clip.py`, `taxonomy.py` | image embedding; themes and interest score |
| `embed.py` | 96-number vectors for "more like this"; theme report and re-scoring |
| `merge.py` | shard files → yearly files |
| `safety.py`, `lexicon.py` | spelling normalisation; what must never be shown; signage and common words |
| `attribute.py` | reads → writers |
| `evaluate.py`, `contact_sheet.py` | measuring it, and looking at it |

## How a scrawl becomes a writer

**Reading.** PP-OCRv6 small (Apache-2.0, bundled in the `rapidocr` wheel) finds text at two sizes.
Each find is read ten times with slightly different margins, slant and tilt, and the readings vote.
Confidence is how much they agree. The runners-up are kept, because on hard handstyles the right name
is often second.

**Crediting.** A word is credited to a writer only if it

1. looks painted. Signs are read far better than graffiti, so the image model looks at each piece of
   lettering and says painted or printed: 96% of 536 lines of known signage are called printed. In
   doubt, the middle one of all sightings of a name decides;
2. is not a brand, an everyday word, a slur, a phone number or a plate. LOVE is on more walls
   than any writer, so no count can clear a dictionary word; `rename` in overrides.csv can. Nor is it
   what is left of such a word (REE for FREE), two of them read as one (DONOT), or one word of a
   message over several lines, nor an ordinary first name (ANDREW): the person a message or a flyer
   is about must not end up listed as a writer;
3. shows up in at least 3 different photos, at 3 places, on 2 days, with repeats of one photo counted
   once. A word that is also a Philadelphia street needs 8 photos at 6 places, mostly off that street;
4. moves around: if more than half the sightings are at one address, it is that address's sign;
5. shows up more often than OCR noise would produce it. Scribble yields the same few strings over and
   over, so a letter-pair model of all reads estimates how often each string turns up by luck. The bar
   rises with the number of photos: three sightings mean something in 1,000 photos, little in 100,000.

Misreads are then folded in with an edit distance that is cheap for shapes OCR confuses (O/D, U/V)
and expensive otherwise. Names of six letters or more that differ by one letter count as one writer.
Three-letter names get no tolerance, so REN never swallows REM. A read that fits two writers about
equally goes to neither.

**Confidence** combines agreement, distance from the name, name length, how well supported the name
is, nearby signage and nearby hits. 0.75 and up shows as "read", 0.5 to 0.75 as "likely".

## How good is it?

**The full scan** (December 2026) covers 99,572 of 99,581 photos; the other 9 could not be downloaded. Text
was found on 60,904 of them, signs included. 199 writers are credited with 2,472 photos.

**Credits are nearly always right.** 288 credits picked at random were checked against the photo by eye: 283
are right, 98% (95% interval: 96% to 99%). The 5 wrong ones were two signs, two other names and one PRAISE
GOD. Afterwards all 340 credits below 0.75 were checked as well, and the 23 wrong ones removed. Every
writer's name was looked at on several photos before it was published.

**Most tags are missed**, so a writer's count is a floor, not a total. 100 other photos spread over all years
and areas were labelled by hand, 33 names a person can read for certain. The scanner reads

| | of 33 names |
|---|---|
| exactly right, first reading | 24% |
| same, counting runners-up | 27% |
| right, give or take look-alike letters | 33% |

Only 2 of the 33 are credited to a writer: most names there turn up too rarely, or are misread too
differently each time, to pass the rules above.

**On drawn pictures.** Everything below comes from `tests/vision/synth.py` (marker and spray fonts, warped
and distressed, on brick, block and shutters). It is useful for comparing settings, not as a forecast.

Two **synthetic** cities of 1,600 photos, scanned end to end. The rules were tuned on A; B was scanned
afterwards with new names.

| synthetic | A | B |
|---|---|---|
| names OCR spells exactly right, first reading | 41% | 50% |
| same, counting runners-up | 49% | 57% |
| credits that are the right writer, give or take one letter | 95% | 94% |
| credits with the exact right spelling | 80% | 90% |
| tags by a known writer that get credited | 52% | 63% |

So on synthetic photos a credit is usually right, about half of all tags are missed, and some names are
spelled consistently wrong (IUF as LUF), which one `rename` fixes. One writer can also appear as two; `attribute
--report` lists likely pairs. With 98,000 photos of random text and 300 planted names, about 265 were
found, plus 18 to 25 misspelt or noise names, so expect some junk writers in the long tail.

### What each part of the OCR buys

400 **synthetic** photos kept apart from tuning, milliseconds per photo on one core:

| detection sizes | readings per find | exact | exact, with runners-up | one letter off at most | ms |
|---|---|---|---|---|---|
| 960 | 1 | 32.0% | 32.0% | 47.8% | 827 |
| 640 + 384 | 1 | 35.1% | - | 51.1% | 610 |
| **640 + 384** | **10** | **37.4%** | **44.7%** | **59.3%** | **699** |
| 768 + 384 | 10 | 37.1% | 44.9% | 58.4% | 1163 |
| 960 + 512 | 10 | 38.5% | 45.8% | 60.1% | 1619 |

Clear lettering reads at 63%, wild lettering at 21%. None of 82 blank or scribbled walls produced a
name. On the 100 real photos, `--scales 960,512` read 44% instead of 38% within tolerance, but took 1.75
times as long and mostly found more signs, so the default stays.

## Fixing mistakes

Edit `data/vision/overrides.csv` (on github.com is fine; saving it re-credits everything, no scan):

| action | name | target | effect |
|---|---|---|---|
| `reject` | `KAOS` | | never a writer again, and gone from the words shown on photos |
| `merge` | `REZOE` | `REZO` | two spellings, one writer |
| `split` | `REZD` | `REZO` | stop folding REZD into REZO (leave the target blank for: into anything) |
| `rename` | `REZO` | `Rezo One` | change how the name is written on the site; with the same name twice, vouch for a writer the rules refuse |
| `drop` | `REZO` | `15302117` | this one photo is not theirs; the target is its 311 request number or its URL |

`python -m pipeline.vision.attribute --explain NAME` says why a name is or is not a writer. If a whole
kind of signage gets through, add the word to `lexicon.py`.

To check quality on real photos:

```sh
python -m pipeline.vision.contact_sheet --sample 100 --blind --out /tmp/sheets   # look, then fill in to-label.csv
python -m pipeline.vision.evaluate /tmp/sheets/to-label.csv                      # precision, recall, worst mistakes
python -m pipeline.vision.evaluate /tmp/sheets/to-label.csv --fit                # make confidence mean what it says
```

## Themes

Themes and the interest score come from CLIP ViT-B/32 (`Xenova/clip-vit-base-patch32`, int8). It is
downloaded once from huggingface.co, and its commit and checksums are then pinned in
`models.lock.json`. Without it, scans still read names and simply leave themes out; those photos are
revisited when the model is available.

The model ranks photos by theme well but does not know where "yes" starts, so each theme is taught from
418 photos labelled by hand (`theme_labels.jsonl`, `probe.py`). How each does on photos kept out of the
teaching:

| theme | says yes | and is right | | theme | says yes | and is right |
|---|---|---|---|---|---|---|
| Tag | 126 | 112 | | Fence | 15 | 10 |
| Pole / sign | 27 | 25 | | Door | 12 | 9 |
| Mailbox / utility box | 25 | 22 | | Roll-down gate | 14 | 8 |
| Bridge / overpass | 27 | 23 | | Concrete / stone | 50 | 38 |
| Ground | 10 | 10 | | Brick wall | 53 | 28 |
| Vehicle | 6 | 6 | | Throw-up | 27 | 18 |
| Window | 20 | 15 | | Sticker / poster | 15 | 12 |
| | | | | Piece / mural | 3 | 3 |

For the rare themes the labelled photos include the model's best guesses, not only random ones. Brick is
the weak one. Political and Memorial come from the painted words instead of the picture. Hearts, skulls,
crowns, animals and faces were tried and dropped: the best guesses were parked cars and door handles.

To improve a theme, add lines to `theme_labels.jsonl`, run `python -m pipeline.vision.embed teach`, then
`python -m pipeline.vision.embed rescore <folder of shard files>`, which takes minutes and needs no
photos. Shard files are kept as workflow artifacts for 90 days for this reason. Theme order is the bit order on the site: append, never reorder.

## Cost

The full scan took 7.5 hours on one 4-core cloud machine: 3.7 photos a second, with downloading, reading and
themes. 20 GitHub runners have not been tried; at the same speed they would need about 25 minutes, at a third
of it a little over an hour. Jobs stop cleanly after 325 minutes and the next run continues. Merging,
crediting and building the full city take about 2 minutes together.

In git: 28 MB of scan text, 10 MB of vectors and 0.2 MB of writers for the whole city. Scheduled
runs rewrite the current year's files, and only when there was something new to read.

## Privacy

Names painted on walls, never people: nothing here links a name to a person or account. Phone
numbers, emails, URLs, handles, addresses, number plates and slurs are cut out of a read, leaving
`[]`, before it is written to any file, and filtered again when the site is built. These are pattern
rules on OCR output: a misread plate or number can slip through. Blocked words are stored as salted
digests; see `safety.py` to add one.
