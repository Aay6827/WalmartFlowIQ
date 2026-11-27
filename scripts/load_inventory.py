"""Post data/synth/inventory.jsonl to a running event-ingest in batches."""
import argparse
import json

import httpx


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--file", default="data/synth/inventory.jsonl")
    p.add_argument("--url", default="http://127.0.0.1:34000")
    p.add_argument("--batch", type=int, default=2000)
    a = p.parse_args()

    with open(a.file, encoding="utf-8") as f:
        rows = [json.loads(line) for line in f]
    totals = {"accepted": 0, "duplicates": 0, "rejected": 0}
    with httpx.Client(base_url=a.url, timeout=60) as c:
        for i in range(0, len(rows), a.batch):
            out = c.post("/v1/inventory/snapshots", json=rows[i:i + a.batch]).json()
            totals["accepted"] += out["accepted"]
            totals["duplicates"] += out["duplicates"]
            totals["rejected"] += len(out["rejected"])
    print(totals)


if __name__ == "__main__":
    main()