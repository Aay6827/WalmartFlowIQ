from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=3, max_length=500)
    as_of: date | None = None


class Source(BaseModel):
    tool: str
    args: dict
    ok: bool
    error: str | None = None


class AskResponse(BaseModel):
    question: str
    status: Literal["answered", "needs_info", "unsupported", "tool_error"]
    intent: str | None
    answer: str
    as_of: date
    grounded: bool
    narrator: str
    fallback: bool
    sources: list[Source]
    facts: dict
