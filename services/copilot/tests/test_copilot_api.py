from fastapi.testclient import TestClient

from copilot_fakes import AS_OF, FakeTools
from copilot_service.app import create_app
from copilot_service.service import CopilotService


def make(tools=None):
    return TestClient(create_app(CopilotService(tools or FakeTools(), today=lambda: AS_OF)))


def ask(client, question, **extra):
    return client.post("/v1/ask", json={"question": question, **extra})


def test_healthz_reports_the_narrator():
    assert make().get("/healthz").json() == {"status": "ok", "narrator": "rule"}


def test_answer_shape():
    r = ask(make(), "When can I get 10 of ITEM-005 to 560001?", as_of="2026-11-28")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "answered" and body["intent"] == "promise" and body["grounded"]
    assert body["sources"][0]["tool"] == "promise" and body["as_of"] == "2026-11-28"


def test_needs_info_and_unsupported_are_200s():
    c = make()
    assert ask(c, "When can I get ITEM-005?").json()["status"] == "needs_info"
    assert ask(c, "Tell me a joke").json()["status"] == "unsupported"


def test_validation():
    c = make()
    assert ask(c, "hi").status_code == 422
    assert ask(c, "x" * 501).status_code == 422
    assert ask(c, "stock of ITEM-001", extra="no").status_code == 422
    assert c.post("/v1/ask", json={"question": "stock of ITEM-001", "as_of": "nope"}).status_code == 422


def test_metrics_count_questions_and_tools():
    c = make(FakeTools(errors={"inventory:DC-KOL": (503, "down")}))
    ask(c, "How much ITEM-003 is in stock?")
    ask(c, "Tell me a joke")
    text = c.get("/metrics").text
    assert 'flowiq_copilot_questions_total{intent="stock",status="answered"} 1.0' in text
    assert 'flowiq_copilot_questions_total{intent="none",status="unsupported"} 1.0' in text
    assert 'flowiq_copilot_tool_calls_total{outcome="ok",tool="inventory"} 4.0' in text
    assert 'flowiq_copilot_tool_calls_total{outcome="error",tool="inventory"} 1.0' in text
    assert "flowiq_copilot_ungrounded_answers_total 0.0" in text
