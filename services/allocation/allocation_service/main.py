import os
from pathlib import Path

from .app import create_app
from .clients import HttpInventoryClient
from .ledger import Ledger
from .service import AllocationService


def get_app():
    db_path = os.getenv("ALLOC_DB_PATH", "data/allocation.db")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    inventory = HttpInventoryClient(os.getenv("INVENTORY_URL", "http://127.0.0.1:34000"))
    return create_app(AllocationService(inventory, Ledger(db_path)))
