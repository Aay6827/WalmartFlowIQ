"""copilot-service: grounded natural-language answers over the FlowIQ services."""
from __future__ import annotations

import time

from fastapi import FastAPI, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest,
)

from .models import AskRequest, AskResponse
from .service import CopilotService


def create_app(service: CopilotService) -> FastAPI:
    registry = CollectorRegistry()
    questions = Counter("flowiq_copilot_questions", "Questions", ["intent", "status"],
                        registry=registry)
    tool_calls = Counter("flowiq_copilot_tool_calls", "Tool calls", ["tool", "outcome"],
                         registry=registry)
    tool_latency = Histogram("flowiq_copilot_tool_seconds", "Tool call latency", ["tool"],
                             registry=registry)
    fallbacks = Counter("flowiq_copilot_llm_fallbacks",
                        "Answers replaced by the rule narrator (llm failed or ungrounded)",
                        registry=registry)
    ungrounded = Counter("flowiq_copilot_ungrounded_answers", "Final answers failing the "
                         "grounding check", registry=registry)
    http_total = Counter("flowiq_http_requests", "HTTP requests", ["method", "path", "status"],
                         registry=registry)
    http_latency = Histogram("flowiq_http_request_duration_seconds", "HTTP latency",
                             ["method", "path"], registry=registry)

    def observer(event, **kw):
        if event == "tool":
            tool_calls.labels(kw["name"], "ok" if kw["ok"] else "error").inc()
            tool_latency.labels(kw["name"]).observe(kw["seconds"])
        elif event == "fallback":
            fallbacks.inc()

    service._observe = observer
    app = FastAPI(title="copilot-service", version="0.1.0")

    @app.middleware("http")
    async def observe(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = route.path if route else "unmatched"
        http_total.labels(request.method, path, str(response.status_code)).inc()
        http_latency.labels(request.method, path).observe(time.perf_counter() - started)
        return response

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "narrator": service._narrator.name}

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.post("/v1/ask", response_model=AskResponse)
    def ask(req: AskRequest):
        response = service.ask(req.question, req.as_of)
        questions.labels(response.intent or "none", response.status).inc()
        if not response.grounded:
            ungrounded.inc()
        return response

    return app
