"""Fetch the full, untrimmed findings of a run from its `full_findings` reference.

Usage (from workflows/cn-astroturf-mapper/worker, with the same CN_INDEX_DIR or
CN_BLOB_CONFIG_JSON as the worker):
    uv run python ../examples/fetch_findings.py result.json > findings.json

result.json is the workflow result (or just its `full_findings` object). The sha256 in the
reference is checked before anything is written.
"""
import json
import sys

from worker.cn import store


def main() -> None:
    with open(sys.argv[1]) as f:
        doc = json.load(f)
    doc = doc.get("result", doc)
    ref = doc.get("full_findings", doc)
    json.dump(store.load_findings(ref), sys.stdout)


if __name__ == "__main__":
    main()
