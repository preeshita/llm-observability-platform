"""
HTTP API for the assistant (Stage 12.5.2). Mounted into the RCA service app,
so it runs in the same Pod with the same LLM settings.

  POST /assistant/ask        {"question": "...", "explain": true|false|null}
  GET  /assistant/questions  supported example questions
"""

import os
from dataclasses import asdict

import httpx
from fastapi import APIRouter
from pydantic import BaseModel, Field

from assistant.ask import answer_question
from assistant.explain import add_interpretation
from assistant.intents import supported_questions

router = APIRouter(prefix="/assistant", tags=["assistant"])


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    explain: bool | None = None   # None = decide automatically


def prometheus_url() -> str:
    return os.getenv("PROMETHEUS_URL", "http://localhost:30090")


@router.post("/ask")
def ask(request: AskRequest):
    with httpx.Client(timeout=15) as client:
        answer = answer_question(request.question, client, prometheus_url())
    add_interpretation(answer, force=request.explain)
    return asdict(answer)


@router.get("/questions")
def questions():
    return {"supported_questions": supported_questions()}
