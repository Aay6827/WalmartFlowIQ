from datetime import datetime, timezone

from event_ingest.store import EventStore
from flowiq_common import DemandEvent, EventType

TS = datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc)


def make(event_id):
    return DemandEvent(event_id=event_id, event_type=EventType.ORDER_PLACED,
                       item_id="ITEM-001", region="south", ts=TS)


def test_duplicate_flags_within_one_batch():
    s = EventStore()
    assert s.insert_many([make("a"), make("a"), make("b")]) == [True, False, True]
    assert s.count() == 2


def test_events_persist_across_reopen(tmp_path):
    path = str(tmp_path / "events.db")
    s1 = EventStore(path)
    s1.insert_many([make("a")])
    s1.close()
    s2 = EventStore(path)
    assert s2.count() == 1
    assert s2.insert_many([make("a")]) == [False]