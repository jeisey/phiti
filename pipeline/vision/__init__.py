"""phiti vision: scan graffiti photos, read the names on them, and rank the writers.

    scan      photos  -> shard files (OCR reads, themes, quality, dhash, embeddings)
    merge     shards  -> data/vision/scan/YYYY.jsonl + data/vision/emb/YYYY.npz
    attribute scan    -> data/vision/writers.json
    export    helpers the site builder calls (scores, co-writers, scrubbed text, neighbours)

See pipeline/vision/README.md and docs/DATA_CONTRACT.md.
"""

# Bump when a change to scan.py/ocr.py should cause every photo to be scanned again.
SCAN_VERSION = "1"
