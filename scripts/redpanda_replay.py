"""Stream demand events through Redpanda and into event-ingest (Kafka REST / pandaproxy).

Produces the first N events of an events.jsonl file to a topic, then consumes them back with
a consumer group and posts each batch to event-ingest. Event ids are idempotent, so running
this over data that is already loaded reports every event as a duplicate: that is the point,
it shows the pipeline can replay without double counting.

No Kafka client library is needed; only httpx and Redpanda's HTTP proxy (port 8082).
"""
import argparse
import json
import time
import uuid
from collections.abc import Callable

import httpx

CT = "application/vnd.kafka.json.v2+json"  # record payloads (produce body, fetched records)
V2 = "application/vnd.kafka.v2+json"  # control calls and their responses
TOPIC = "flowiq.demand-events"


def wait_for_proxy(proxy: httpx.Client, seconds: float = 120.0,
                   sleep: Callable[[float], None] = time.sleep) -> None:
    """Redpanda reports healthy before its HTTP proxy answers; wait until GET /brokers works."""
    deadline, last = time.monotonic() + seconds, "no response"
    while True:
        try:
            r = proxy.get("/brokers", headers={"Accept": V2})
            if r.status_code == 200:
                return
            last = f"HTTP {r.status_code}"
        except httpx.TransportError as exc:
            last = exc.__class__.__name__
        if time.monotonic() >= deadline:
            raise SystemExit(f"Redpanda HTTP proxy not ready after {seconds:.0f}s ({last})")
        sleep(2.0)


def produce(proxy: httpx.Client, topic: str, events: list[dict], batch: int = 500,
            attempts: int = 5, sleep: Callable[[float], None] = time.sleep) -> int:
    """Send events in batches; retry timeouts and 5xx (the first call creates the topic)."""
    sent = 0
    for i in range(0, len(events), batch):
        chunk = events[i:i + batch]
        body = {"records": [{"key": e["event_id"], "value": e} for e in chunk]}
        for attempt in range(1, attempts + 1):
            try:
                r = proxy.post(f"/topics/{topic}", headers={"Content-Type": CT, "Accept": V2},
                               json=body)
                if r.status_code < 500:
                    r.raise_for_status()
                    break
            except httpx.TransportError:
                if attempt == attempts:
                    raise
            else:
                if attempt == attempts:
                    r.raise_for_status()
            sleep(2.0 * attempt)
        sent += len(chunk)
    return sent


def open_consumer(proxy: httpx.Client, group: str, topic: str) -> str:
    """Create a consumer instance subscribed to `topic`; returns its path on the proxy."""
    name = f"replay-{uuid.uuid4().hex[:8]}"
    r = proxy.post(f"/consumers/{group}", headers={"Content-Type": V2, "Accept": V2},
                   json={"name": name, "format": "json", "auto.offset.reset": "earliest",
                         "auto.commit.enable": "false"})
    r.raise_for_status()
    path = f"/consumers/{group}/instances/{name}"  # do not trust the advertised host in base_uri
    proxy.post(f"{path}/subscription", headers={"Content-Type": V2},
               json={"topics": [topic]}).raise_for_status()
    return path


def post_events(ingest: httpx.Client, events: list[dict], chunk: int = 1000) -> dict:
    """Post to event-ingest in chunks: a single fetch can hold more than its batch limit."""
    out = {"accepted": 0, "duplicates": 0, "rejected": 0}
    for i in range(0, len(events), chunk):
        r = ingest.post("/v1/events/batch", json=events[i:i + chunk])
        r.raise_for_status()
        body = r.json()
        out["accepted"] += body["accepted"]
        out["duplicates"] += body["duplicates"]
        out["rejected"] += len(body["rejected"])
    return out


def drain(proxy, ingest, path, expected, deadline_s=60.0):
    """Fetch records until `expected` events were handed to event-ingest or time runs out."""
    totals = {"consumed": 0, "accepted": 0, "duplicates": 0, "rejected": 0}
    deadline = time.monotonic() + deadline_s
    while totals["consumed"] < expected and time.monotonic() < deadline:
        r = proxy.get(f"{path}/records", params={"timeout": 1000, "max_bytes": 1_000_000},
                      headers={"Accept": CT})
        r.raise_for_status()
        records = r.json()
        if not records:
            continue
        events = [rec["value"] for rec in records]
        body = post_events(ingest, events)
        totals["consumed"] += len(events)
        totals["accepted"] += body["accepted"]
        totals["duplicates"] += body["duplicates"]
        totals["rejected"] += body["rejected"]
        proxy.post(f"{path}/offsets", headers={"Content-Type": V2}, json={"partitions": [
            {"topic": rec["topic"], "partition": rec["partition"], "offset": rec["offset"]}
            for rec in records]})
    return totals


def run(proxy: httpx.Client, ingest: httpx.Client, events: list[dict], topic: str, group: str,
        deadline_s: float = 60.0) -> dict:
    wait_for_proxy(proxy)
    sent = produce(proxy, topic, events)  # also creates the topic on first use
    path = open_consumer(proxy, group, topic)  # "earliest" reads what was just produced
    try:
        totals = drain(proxy, ingest, path, sent, deadline_s)
    finally:
        proxy.delete(path, headers={"Content-Type": V2})
    return {"produced": sent, **totals}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--events", default="data/synth/events.jsonl")
    ap.add_argument("--proxy", default="http://127.0.0.1:8082")
    ap.add_argument("--ingest", default="http://127.0.0.1:34000")
    ap.add_argument("--topic", default=TOPIC)
    ap.add_argument("--group", default="flowiq-ingest")
    ap.add_argument("--limit", type=int, default=2000)
    ap.add_argument("--deadline", type=float, default=60.0)
    a = ap.parse_args()

    with open(a.events, encoding="utf-8") as f:
        events = [json.loads(line) for _, line in zip(range(a.limit), f)]
    with httpx.Client(base_url=a.proxy, timeout=60) as proxy, \
            httpx.Client(base_url=a.ingest, timeout=60) as ingest:
        result = run(proxy, ingest, events, a.topic, a.group, a.deadline)
    print(result)
    if result["consumed"] < result["produced"]:
        raise SystemExit(f"only {result['consumed']} of {result['produced']} events came back")


if __name__ == "__main__":
    main()
