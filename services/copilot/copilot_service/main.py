import os

from .app import create_app
from .narrators import LlmNarrator
from .service import CopilotService
from .tools import HttpTools


def get_app():
    tools = HttpTools(
        inventory_url=os.getenv("INVENTORY_URL", "http://127.0.0.1:34000"),
        forecast_url=os.getenv("FORECAST_URL", "http://127.0.0.1:34002"),
        replenishment_url=os.getenv("REPLENISHMENT_URL", "http://127.0.0.1:34003"),
        promise_url=os.getenv("PROMISE_URL", "http://127.0.0.1:34005"))
    narrator = None
    key = os.getenv("ANTHROPIC_API_KEY")
    if os.getenv("COPILOT_NARRATOR", "rule") == "llm" and key:
        narrator = LlmNarrator(key, os.getenv("COPILOT_MODEL", "claude-sonnet-5-5"))
    return create_app(CopilotService(tools, narrator))
