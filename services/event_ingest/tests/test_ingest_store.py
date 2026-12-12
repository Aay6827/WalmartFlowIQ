from datetime import datetime, timezone

import pytest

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


def test_insert_many_rolls_back_entire_batch_on_database_error():
    import sqlite3

    s = EventStore()

    s._conn.execute(
        """
        CREATE TRIGGER fail_bad_event
        BEFORE INSERT ON events
        WHEN NEW.event_id = 'bad'
        BEGIN
            SELECT RAISE(ABORT, 'forced test failure');
        END;
        """
    )
    s._conn.commit()

    with pytest.raises(sqlite3.IntegrityError, match="forced test failure"):
        s.insert_many([make("good"), make("bad")])

    assert s.count() == 0

    # The connection remains usable after rollback.
    assert s.insert_many([make("good")]) == [True]
    assert s.count() == 1

    s.close()

