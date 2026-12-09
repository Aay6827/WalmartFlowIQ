import os

from .app import create_app
from .breaker import CircuitBreaker
from .ratelimit import RateLimiter
from .upstream import Upstream

SERVICES = {  # name -> (env var, default URL, timeout seconds)
    "inventory": ("INVENTORY_URL", "http://127.0.0.1:34000", 10.0),
    "feature": ("FEATURE_URL", "http://127.0.0.1:34001", 10.0),
    "forecast": ("FORECAST_URL", "http://127.0.0.1:34002", 15.0),
    "replenishment": ("REPLENISHMENT_URL", "http://127.0.0.1:34003", 15.0),
    "allocation": ("ALLOCATION_URL", "http://127.0.0.1:34004", 10.0),
    "promise": ("PROMISE_URL", "http://127.0.0.1:34005", 10.0),
    "copilot": ("COPILOT_URL", "http://127.0.0.1:34006", 30.0),
}


def get_app():
    urls = {name: os.getenv(env, default) for name, (env, default, _) in SERVICES.items()}
    threshold = int(os.getenv("GATEWAY_BREAKER_FAILURES", "5"))
    reset = float(os.getenv("GATEWAY_BREAKER_RESET_SECONDS", "10"))
    upstreams = {name: Upstream(name, urls[name], timeout, CircuitBreaker(threshold, reset))
                 for name, (_, _, timeout) in SERVICES.items() if name != "feature"}
    keys = {k.strip() for k in os.getenv("GATEWAY_API_KEYS", "").split(",") if k.strip()}
    rate = float(os.getenv("GATEWAY_RATE_PER_SECOND", "50"))
    burst = int(os.getenv("GATEWAY_BURST", "100"))
    return create_app(upstreams, urls, api_keys=keys, limiter=RateLimiter(rate, burst))
