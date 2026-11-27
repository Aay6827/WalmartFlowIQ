import os
from datetime import date

from flowiq_features import PromoCalendar

from .app import create_app
from .client import HttpIngestClient


def _ranges(spec: str):
    out = []
    for part in filter(None, spec.split(",")):
        start, end = part.split(":")
        out.append((date.fromisoformat(start), date.fromisoformat(end)))
    return out


def get_app():
    calendar = PromoCalendar.from_promos_json(
        os.getenv("PROMOS_PATH", "data/synth/promos.json"),
        festive=_ranges(os.getenv("FESTIVE_RANGES", "2026-10-28:2026-11-10")),
    )
    ingest = HttpIngestClient(os.getenv("INGEST_URL", "http://127.0.0.1:34000"))
    return create_app(ingest, calendar, date.fromisoformat(os.getenv("DATA_START", "2026-08-30")))