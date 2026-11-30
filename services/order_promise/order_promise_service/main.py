import os

from .app import create_app
from .clients import HttpForecastClient, HttpInventoryClient
from .service import PromiseService


def get_app():
    inventory = HttpInventoryClient(os.getenv("INVENTORY_URL", "http://127.0.0.1:34000"))
    forecast = HttpForecastClient(os.getenv("FORECAST_URL", "http://127.0.0.1:34002"))
    reroute = os.getenv("PROMISE_REROUTE", "1") != "0"
    return create_app(PromiseService(inventory, forecast, reroute_on_risk=reroute))
