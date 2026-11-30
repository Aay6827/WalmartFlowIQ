import json

import httpx
import pytest

from copilot_fakes import AS_OF, FakeTools
from copilot_service.narrators import LlmNarrator, NarratorError, RuleNarrator
from copilot_service.service import CopilotService


def svc(tools=None, narrator=None):
    return CopilotService(tools or FakeTools(), narrator, today=lambda: AS_OF)


def test_promise_answer_is_grounded_and_cites_the_tool():
    r = svc().ask("When can I get 10 of ITEM-005 to 560001?")
    assert r.status == "answered" and r.grounded and r.narrator == "rule"
    assert "2026-11-30" in r.answer and "96%" in r.answer and "DC-BLR x10" in r.answer
    assert [(s.tool, s.ok) for s in r.sources] == [("promise", True)]


def test_reorder_answer_explains_the_decision():
    r = svc().ask("Why is DC-BLR not reordering ITEM-001?")
    assert r.status == "answered" and r.grounded
    assert "hold, no order needed" in r.answer and "192 units above the reorder point" in r.answer
    assert "95%" in r.answer and "Latest snapshot: on hand 120" in r.answer
    assert r.facts["margin_to_reorder_point"] == 192


def test_policy_note_ends_with_a_full_stop_before_the_snapshot_sentence():
    r = svc().ask("Why is DC-BLR not reordering ITEM-001?")
    assert "above reorder point 420. Latest snapshot" in r.answer


def test_reorder_answer_when_an_order_is_recommended():
    r = svc(FakeTools(action="order")).ask("Should DC-BLR reorder ITEM-001?")
    assert "order 300 units" in r.answer and "40 units below the reorder point" in r.answer
    assert r.grounded


def test_forecast_answer_uses_computed_totals():
    r = svc().ask("What is the demand forecast for ITEM-001 at DC-BLR?")
    assert r.grounded and r.facts["days"] == 7
    assert r.facts["total_p50"] == pytest.approx(433.7, abs=0.05)
    assert r.facts["peak_p50"] == 70.4 and "model hgbq-" in r.answer


def test_stock_for_all_dcs_reports_the_best_node():
    tools = FakeTools(stock={"DC-HYD": {"on_hand": 900, "reserved": 0}})
    r = svc(tools).ask("How much ITEM-003 is in stock?")
    assert r.grounded and r.facts["best_node"] == "DC-HYD"
    assert r.facts["total_available"] == 4 * 112 + 900
    assert len(tools.calls) == 5


def test_stock_for_one_dc():
    r = svc().ask("stock of ITEM-001 at DC-DEL")
    assert r.grounded and "112 units available" in r.answer and "2026-11-27" in r.answer


def test_missing_information_asks_and_calls_no_tool():
    tools = FakeTools()
    r = svc(tools).ask("When can I get ITEM-005?")
    assert r.status == "needs_info" and "PIN" in r.answer and tools.calls == []


def test_unsupported_question_lists_what_is_supported():
    tools = FakeTools()
    r = svc(tools).ask("Tell me a joke")
    assert r.status == "unsupported" and "delivery promises" in r.answer and tools.calls == []


def test_tool_failure_is_reported_not_hidden():
    r = svc(FakeTools(errors={"promise": (409, "insufficient stock: 3 available, 10 requested")})
            ).ask("When can I get 10 of ITEM-005 to 560001?")
    assert r.status == "tool_error" and "insufficient stock: 3 available" in r.answer
    assert r.grounded and r.sources[0].ok is False


def test_partial_stock_failure_still_answers_and_names_the_gap():
    r = svc(FakeTools(errors={"inventory:DC-KOL": (503, "inventory unreachable")})
            ).ask("How much ITEM-003 is in stock?")
    assert r.status == "answered" and "Missing:" in r.answer and "DC-KOL" in r.answer
    assert r.facts["nodes_reporting"] == 4


def test_reorder_with_failed_replenishment_says_so():
    r = svc(FakeTools(errors={"replenishment": (502, "forecast unavailable")})
            ).ask("Should DC-BLR reorder ITEM-001?")
    assert "could not evaluate" in r.answer and r.grounded


class Scripted:
    name = "llm"

    def __init__(self, text=None, error=None):
        self.text, self.error = text, error

    def narrate(self, question, intent, results, facts):
        if self.error:
            raise self.error
        return self.text


def test_grounded_llm_answer_is_used():
    r = svc(narrator=Scripted("ITEM-001 at DC-BLR has 112 units available.")
            ).ask("stock of ITEM-001 at DC-BLR")
    assert r.narrator == "llm" and r.fallback is False and r.grounded


def test_llm_answer_with_an_invented_number_falls_back():
    r = svc(narrator=Scripted("ITEM-001 at DC-BLR has 5000 units available.")
            ).ask("stock of ITEM-001 at DC-BLR")
    assert r.narrator == "rule" and r.fallback is True and r.grounded
    assert "5000" not in r.answer


def test_llm_answer_with_an_invented_date_falls_back():
    r = svc(narrator=Scripted("It will arrive on 2026-12-25 with 96% confidence.")
            ).ask("When can I get 10 of ITEM-005 to 560001?")
    assert r.fallback is True and "2026-12-25" not in r.answer


def test_llm_failure_falls_back_to_the_rule_answer():
    r = svc(narrator=Scripted(error=NarratorError("down"))).ask("stock of ITEM-001 at DC-BLR")
    assert r.narrator == "rule" and r.fallback is True and r.status == "answered"


def test_default_as_of_comes_from_the_clock():
    tools = FakeTools()
    svc(tools).ask("stock of ITEM-001 at DC-BLR")
    assert tools.calls[0].args["as_of"] == "2026-11-27"


def test_every_rule_answer_passes_the_grounding_check():
    questions = ["When can I get 10 of ITEM-005 to 560001?", "Why is DC-BLR not reordering ITEM-001?",
                 "Forecast for ITEM-002 at DC-MUM", "stock of ITEM-004", "stock of ITEM-004 in Delhi"]
    for q in questions:
        for action in ("hold", "order"):
            assert svc(FakeTools(action=action)).ask(q).grounded, q


# --- LLM narrator over HTTP -------------------------------------------------------------

def llm(handler):
    return LlmNarrator("test-key", "model-x", url="https://llm.test/v1/messages",
                       transport=httpx.MockTransport(handler))


def test_llm_narrator_sends_data_and_returns_text():
    seen = {}

    def handler(request):
        seen["headers"], seen["body"] = request.headers, json.loads(request.content)
        return httpx.Response(200, json={"content": [{"type": "text", "text": " 112 units. "}]})

    tools = FakeTools()
    r = svc(tools, llm(handler)).ask("stock of ITEM-001 at DC-BLR")
    assert r.narrator == "llm" and r.answer == "112 units."
    assert seen["headers"]["x-api-key"] == "test-key"
    assert seen["body"]["model"] == "model-x" and "ONLY" in seen["body"]["system"]
    content = seen["body"]["messages"][0]["content"]
    assert "<tool_results>" in content and '"on_hand": 120' in content


@pytest.mark.parametrize("response", [
    httpx.Response(500, text="boom"),
    httpx.Response(200, json={"unexpected": True}),
    httpx.Response(200, json={"content": [{"type": "text", "text": "  "}]})])
def test_llm_errors_raise_narrator_error(response):
    n = llm(lambda request: response)
    with pytest.raises(NarratorError):
        n.narrate("q", None, [], {})


def test_llm_connection_failure_falls_back():
    def boom(request):
        raise httpx.ConnectError("no route")

    r = svc(narrator=llm(boom)).ask("stock of ITEM-001 at DC-BLR")
    assert r.narrator == "rule" and r.fallback is True


def test_rule_narrator_is_the_default():
    assert isinstance(svc()._narrator, RuleNarrator)
