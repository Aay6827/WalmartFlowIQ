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

import httpx

CT = "application/vnd.kafka.json.v2+json"  # record payloads (produce body, fetched records)
V2 = "application/vnd.kafka.v2+json"  # control calls and their responses
TOPIC = "flowiq.demand-events"


def produce(proxy: httpx.Client, topic: str, events: list[dict], batch: int = 500) -> int:
    if batch <= 0:
        raise ValueError("batch must be positive")

    sent = 0
    for i in range(0, len(events), batch):
        chunk = events[i:i + batch]
        r = proxy.post(
            f"/topics/{topic}",
            headers={"Content-Type": CT, "Accept": V2},
            json={"records": [{"key": e["event_id"], "value": e} for e in chunk]},
        )
        r.raise_for_status()
        body = r.json()
        offsets = body.get("offsets", [])

        if len(offsets) != len(chunk):
            raise RuntimeError(
                f"Produce acknowledgement count mismatch: expected {len(chunk)}, "
                f"received {len(offsets)}"
            )

        failures = [
            item for item in offsets
            if item.get("error_code", 0) != 0
            or not isinstance(item.get("offset"), int)
            or item["offset"] < 0
        ]
        if failures:
            raise RuntimeError(f"Redpanda produce failed: {failures}")

        sent += len(chunk)

    return sent

def open_consumer(proxy: httpx.Client, group: str, topic: str) -> str:
    """Create and subscribe a consumer; clean it up if subscription fails."""
    name = f"replay-{uuid.uuid4().hex[:8]}"
    r = proxy.post(
        f"/consumers/{group}",
        headers={"Content-Type": V2, "Accept": V2},
        json={
            "name": name,
            "format": "json",
            "auto.offset.reset": "earliest",
            "auto.commit.enable": "false",
        },
    )
    r.raise_for_status()

    path = f"/consumers/{group}/instances/{name}"

    try:
        subscription = proxy.post(
            f"{path}/subscription",
            headers={"Content-Type": V2},
            json={"topics": [topic]},
        )
        subscription.raise_for_status()
    except Exception:
        try:
            proxy.delete(path, headers={"Content-Type": V2})
        except Exception:
            pass
        raise

    return path

def post_events(ingest: httpx.Client, events: list[dict], chunk: int = 1000) -> dict:
    """Post events in bounded chunks and validate ingestion accounting."""
    if chunk <= 0:
        raise ValueError("chunk must be positive")

    out = {"accepted": 0, "duplicates": 0, "rejected": 0}

    for i in range(0, len(events), chunk):
        batch = events[i:i + chunk]
        r = ingest.post("/v1/events/batch", json=batch)
        r.raise_for_status()
        body = r.json()

        try:
            accepted = body["accepted"]
            duplicates = body["duplicates"]
            rejected = len(body["rejected"])
        except (KeyError, TypeError) as exc:
            raise RuntimeError(f"Invalid event-ingest response: {body}") from exc

        if any(not isinstance(v, int) or v < 0
               for v in (accepted, duplicates, rejected)):
            raise RuntimeError(f"Invalid ingestion counts: {body}")

        if accepted + duplicates + rejected != len(batch):
            raise RuntimeError(
                f"Ingestion accounting mismatch: submitted {len(batch)}, "
                f"accounted for {accepted + duplicates + rejected}"
            )

        out["accepted"] += accepted
        out["duplicates"] += duplicates
        out["rejected"] += rejected

    return out

def drain(proxy, ingest, path, expected, deadline_s=60.0):
    """Ingest and commit records until all expected events are processed or timeout."""
    if expected < 0:
        raise ValueError("expected cannot be negative")
    if deadline_s <= 0:
        raise ValueError("deadline_s must be positive")

    totals = {"consumed": 0, "accepted": 0, "duplicates": 0, "rejected": 0}
    deadline = time.monotonic() + deadline_s

    while totals["consumed"] < expected:
        remaining_time = deadline - time.monotonic()
        if remaining_time <= 0:
            break

        fetch_timeout_ms = max(1, min(1000, int(remaining_time * 1000)))
        r = proxy.get(
            f"{path}/records",
            params={"timeout": fetch_timeout_ms, "max_bytes": 1_000_000},
            headers={"Accept": CT},
            timeout=max(0.001, remaining_time),
        )
        r.raise_for_status()
        records = r.json()

        if not records:
            continue

        remaining = expected - totals["consumed"]
        records = records[:remaining]
        events = [rec["value"] for rec in records]

        # Never commit a batch containing rejected events. Successfully
        # ingested records are safe to replay because event IDs are idempotent.
        body = post_events(ingest, events)
        if body["rejected"]:
            raise RuntimeError(
                f"Event-ingest rejected {body['rejected']} events; offsets were not committed"
            )

        # Kafka commits the next offset to consume, not the last processed offset.
        next_offsets = {}
        for rec in records:
            key = (rec["topic"], rec["partition"])
            next_offsets[key] = max(next_offsets.get(key, 0), rec["offset"] + 1)

        commit = proxy.post(
            f"{path}/offsets",
            headers={"Content-Type": V2},
            json={
                "partitions": [
                    {"topic": topic, "partition": partition, "offset": offset}
                    for (topic, partition), offset in next_offsets.items()
                ]
            },
        )
        commit.raise_for_status()

        # Kafka REST Proxy may return an empty 204 on success.
        if commit.content:
            commit_body = commit.json()
            commit_offsets = commit_body.get("offsets", [])
            failures = [
                item for item in commit_offsets
                if item.get("error_code", 0) != 0
            ]
            if failures:
                raise RuntimeError(f"Redpanda offset commit failed: {failures}")

        totals["consumed"] += len(events)
        totals["accepted"] += body["accepted"]
        totals["duplicates"] += body["duplicates"]
        totals["rejected"] += body["rejected"]

    if totals["consumed"] < expected:
        raise TimeoutError(
            f"Replay deadline exceeded: processed {totals['consumed']} "
            f"of {expected} expected events"
        )

    return totals

def run(proxy: httpx.Client, ingest: httpx.Client, events: list[dict], topic: str, group: str,
        deadline_s: float = 60.0) -> dict:
    # The caller provisions this topic before replay.
    sent = produce(proxy, topic, events)
    path = open_consumer(proxy, group, topic)

    try:
        totals = drain(proxy, ingest, path, sent, deadline_s)
    except Exception:
        # Preserve the original processing error if cleanup also fails.
        try:
            proxy.delete(path, headers={"Content-Type": V2})
        except Exception:
            pass
        raise
    else:
        cleanup = proxy.delete(path, headers={"Content-Type": V2})
        cleanup.raise_for_status()

    return {"topic": topic, "produced": sent, **totals}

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
    with httpx.Client(base_url=a.proxy, timeout=30) as proxy, \
            httpx.Client(base_url=a.ingest, timeout=60) as ingest:
        result = run(proxy, ingest, events, a.topic, a.group, a.deadline)
    print(result)
    if result["consumed"] < result["produced"]:
        raise SystemExit(f"only {result['consumed']} of {result['produced']} events came back")


if __name__ == "__main__":
    main()
