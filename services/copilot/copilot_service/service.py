"""Copilot orchestration: parse, call tools, narrate, verify."""
from __future__ import annotations

from datetime import date
from typing import Callable

from . import planner
from .facts import derive
from .grounding import ungrounded
from .models import AskResponse, Source
from .narrators import Narrator, NarratorError, RuleNarrator
from .tools import Tools


class CopilotService:
    def __init__(self, tools: Tools, narrator: Narrator | None = None,
                 today: Callable[[], date] = date.today, observer=None) -> None:
        self._tools = tools
        self._rule = RuleNarrator()
        self._narrator = narrator or self._rule
        self._today = today
        self._observe = observer or (lambda event, **kw: None)

    def ask(self, question: str, as_of: date | None = None) -> AskResponse:
        as_of = as_of or self._today()
        intent = planner.parse(question)

        def reply(status, answer, **kw):
            return AskResponse(question=question, status=status, intent=intent.kind,
                               answer=answer, as_of=as_of, grounded=kw.pop("grounded", True),
                               narrator=kw.pop("narrator", "none"),
                               fallback=kw.pop("fallback", False),
                               sources=kw.pop("sources", []), facts=kw.pop("facts", {}))

        if intent.kind is None:
            return reply("unsupported", planner.HELP)
        if intent.missing:
            return reply("needs_info", "To answer that I also need " + " and ".join(intent.missing)
                         + ".")

        results = []
        for call in planner.plan(intent, as_of):
            result = self._tools.run(call)
            self._observe("tool", name=call.name, ok=result.ok, seconds=result.seconds)
            results.append(result)
        sources = [Source(tool=r.call.name, args=r.call.args, ok=r.ok,
                          error=None if r.ok else str(r.error["detail"])) for r in results]
        facts = derive(intent, results)

        def check(text: str) -> bool:
            return not ungrounded(text, [r.data if r.ok else r.error for r in results],
                                  [r.call.args for r in results], facts, question,
                                  as_of.isoformat())

        text, used, fallback = None, self._narrator.name, False
        if self._narrator is not self._rule:
            try:
                text = self._narrator.narrate(question, intent, results, facts)
                if not check(text):
                    text, fallback = None, True
            except NarratorError:
                text, fallback = None, True
            if fallback:
                self._observe("fallback")
        if text is None:
            text, used = self._rule.narrate(question, intent, results, facts), self._rule.name
        grounded = check(text)
        status = "answered" if any(r.ok for r in results) else "tool_error"
        return reply(status, text, grounded=grounded, narrator=used, fallback=fallback,
                     sources=sources, facts=facts)
