import os
from pathlib import Path

from .app import create_app


def get_app():
    path = os.getenv("EVENT_DB_PATH", "data/event_ingest.db")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return create_app(path, int(os.getenv("MAX_BATCH", "5000")))