import os

from .app import create_app
from .clients import HttpForecastClient, HttpInventoryClient


def get_app():
    return create_app(
        HttpForecastClient(os.getenv("FORECAST_URL", "http://127.0.0.1:34002")),
        HttpInventoryClient(os.getenv("INVENTORY_URL", "http://127.0.0.1:34000")),
    )