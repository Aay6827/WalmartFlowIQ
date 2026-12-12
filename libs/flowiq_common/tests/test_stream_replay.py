"""Replay script against a fake Redpanda HTTP proxy and a fake event-ingest."""
import importlib.util
import json
from pathlib import Path

import httpx

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "redpanda_replay.py"
spec = importlib.util.spec_from_file_location("redpanda_replay_script", SCRIPT)
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


class FakeBroker:
    def __init__(self):
        self.log, self.committed, self.cursor, self.deleted = [], [], 0, False
        self.seen_ids = set()

    def proxy(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.startswith("/topics/"):
            offsets = []
            for rec in json.loads(request.content)["records"]:
                offset = len(self.log)
                self.log.append(rec["value"])
                offsets.append({
                    "partition": 0,
                    "offset": offset,
                    "error_code": 0,
                })
            return httpx.Response(200, json={"offsets": offsets})
        if request.method == "POST" and path.startswith("/consumers/") and "/instances/" not in path:
            return httpx.Response(200, json={"instance_id": "x", "base_uri": "http://elsewhere/x"})
        if path.endswith("/subscription"):
            return httpx.Response(204)
        if path.endswith("/records"):
            chunk = self.log[self.cursor:self.cursor + 3]
            recs = [{"topic": "t", "partition": 0, "offset": self.cursor + i, "value": v}
                    for i, v in enumerate(chunk)]
            self.cursor += len(chunk)
            return httpx.Response(200, json=recs)
        if path.endswith("/offsets"):
            self.committed.append(json.loads(request.content))
            return httpx.Response(204)
        if request.method == "DELETE":
            self.deleted = True
            return httpx.Response(204)
        return httpx.Response(404)

    def ingest(self, request: httpx.Request) -> httpx.Response:
        events = json.loads(request.content)
        fresh = [e for e in events if e["event_id"] not in self.seen_ids]
        self.seen_ids.update(e["event_id"] for e in events)
        return httpx.Response(200, json={"accepted": len(fresh), "duplicates": len(events) - len(fresh),
                                         "rejected": []})


def events(n):
    return [{"event_id": f"e{i}", "event_type": "search", "item_id": "ITEM-001",
             "region": "south", "ts": "2026-08-30T00:01:00Z"} for i in range(n)]


def clients(broker):
    return (httpx.Client(base_url="http://rp", transport=httpx.MockTransport(broker.proxy)),
            httpx.Client(base_url="http://ing", transport=httpx.MockTransport(broker.ingest)))


def test_every_produced_event_reaches_ingest_and_the_consumer_is_closed():
    broker = FakeBroker()
    proxy, ingest = clients(broker)
    out = replay.run(proxy, ingest, events(10), "t", "g", deadline_s=5)
    assert out == {"topic": "t", "produced": 10, "consumed": 10, "accepted": 10, "duplicates": 0, "rejected": 0}
    assert broker.deleted and broker.committed


def test_replaying_already_loaded_events_is_reported_as_duplicates():
    broker = FakeBroker()
    broker.seen_ids.update(e["event_id"] for e in events(6))
    proxy, ingest = clients(broker)
    out = replay.run(proxy, ingest, events(6), "t", "g", deadline_s=5)
    assert out["accepted"] == 0 and out["duplicates"] == 6


def test_produce_batches_large_inputs():
    broker = FakeBroker()
    proxy, _ = clients(broker)
    assert replay.produce(proxy, "t", events(1200), batch=500) == 1200
    assert len(broker.log) == 1200


def test_large_fetches_are_posted_to_ingest_in_chunks_under_its_batch_limit():
    seen = []

    def ingest(request):
        batch = json.loads(request.content)
        seen.append(len(batch))
        if len(batch) > 1000:
            return httpx.Response(413)
        return httpx.Response(200, json={"accepted": len(batch), "duplicates": 0, "rejected": []})

    client = httpx.Client(base_url="http://ing", transport=httpx.MockTransport(ingest))
    out = replay.post_events(client, events(2500))
    assert out == {"accepted": 2500, "duplicates": 0, "rejected": 0}
    assert seen == [1000, 1000, 500]
from pytest import raises


def test_producer_rejects_partial_acknowledgements():
    def partial_ack(request):
        return httpx.Response(200, json={
            "offsets": [{
                "partition": 0,
                "offset": 0,
                "error_code": 0,
            }]
        })

    client = httpx.Client(
        base_url="http://rp",
        transport=httpx.MockTransport(partial_ack),
    )

    with raises(RuntimeError, match="acknowledgement count mismatch"):
        replay.produce(client, "t", events(2))


def test_failed_ingestion_does_not_commit_offsets():
    broker = FakeBroker()
    proxy, _ = clients(broker)

    failing_ingest = httpx.Client(
        base_url="http://ing",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(500)
        ),
    )

    with raises(httpx.HTTPStatusError):
        replay.run(proxy, failing_ingest, events(3), "t", "g", deadline_s=5)

    assert broker.committed == []
    assert broker.deleted


def test_subscription_failure_attempts_consumer_cleanup():
    deleted = []

    def handler(request):
        if request.method == "POST" and "/instances/" not in request.url.path:
            return httpx.Response(200, json={"instance_id": "x"})

        if request.method == "POST" and request.url.path.endswith("/subscription"):
            return httpx.Response(500)

        if request.method == "DELETE":
            deleted.append(request.url.path)
            return httpx.Response(204)

        return httpx.Response(404)

    client = httpx.Client(
        base_url="http://rp",
        transport=httpx.MockTransport(handler),
    )

    with raises(httpx.HTTPStatusError):
        replay.open_consumer(client, "g", "t")

    assert len(deleted) == 1


def test_drain_raises_when_deadline_expires(monkeypatch):
    broker = FakeBroker()
    proxy, ingest = clients(broker)

    ticks = iter([0.0, 0.0, 2.0])
    monkeypatch.setattr(replay.time, "monotonic", lambda: next(ticks))

    with raises(TimeoutError, match="deadline exceeded"):
        replay.drain(proxy, ingest, "/consumer", 1, deadline_s=1)


def test_ingestion_accounting_mismatch_is_rejected():
    client = httpx.Client(
        base_url="http://ing",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={"accepted": 1, "duplicates": 0, "rejected": []},
            )
        ),
    )

    with raises(RuntimeError, match="accounting mismatch"):
        replay.post_events(client, events(2))
def test_rejected_events_do_not_commit_offsets():
    broker = FakeBroker()
    proxy, _ = clients(broker)

    rejecting_ingest = httpx.Client(
        base_url="http://ing",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={"accepted": 2, "duplicates": 0, "rejected": [{"event_id": "e2"}]},
            )
        ),
    )

    with raises(RuntimeError, match="rejected 1 events"):
        replay.run(proxy, rejecting_ingest, events(3), "t", "g", deadline_s=5)

    assert broker.committed == []
    assert broker.deleted


def test_committed_offsets_are_next_offsets():
    broker = FakeBroker()
    proxy, ingest = clients(broker)

    replay.run(proxy, ingest, events(4), "t", "g", deadline_s=5)

    committed = [
        partition["offset"]
        for request in broker.committed
        for partition in request["partitions"]
    ]

    assert committed == [3, 4]
