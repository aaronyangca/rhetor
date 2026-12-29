"""A stream that stops partway must fail the turn, never save partial text."""

from types import SimpleNamespace as NS

import pytest

from app import llm
from app.llm.base import LLMError
from app.llm.schemas import ADVANCE_SCHEMA, TURN_SCHEMA


def run(app, monkeypatch, chunks, schema=ADVANCE_SCHEMA):
    monkeypatch.setitem(llm.PROVIDER_IMPLS, "openai", NS(stream=lambda **kw: iter(chunks)))
    monkeypatch.setattr(llm, "_provider_key", lambda user, provider: "k")
    with app.app_context():
        out = list(llm.stream_generation(
            user=NS(id=1), provider="openai", model="m", system="s", history=[], schema=schema,
        ))
    return out[-1][2]


def test_a_document_cut_off_mid_sentence_is_an_error(app, monkeypatch):
    """The Stage 3 case: the stream just stopped — no error, no length limit."""
    chunks = ['{"reply": "Stage 3 produced.", "document": "## Ranking\\n\\nOpposition must engage it or their entire comparative (']
    with pytest.raises(LLMError, match="partway through the document"):
        run(app, monkeypatch, chunks)


def test_a_reply_cut_off_is_an_error(app, monkeypatch):
    with pytest.raises(LLMError, match="partway through the reply"):
        run(app, monkeypatch, ['{"reply": "Cut seed'], schema=TURN_SCHEMA)


def test_opening_a_stage_without_a_document_is_an_error(app, monkeypatch):
    with pytest.raises(LLMError, match="without the document"):
        run(app, monkeypatch, ['{"reply": "Done."}'])


def test_a_complete_response_still_passes(app, monkeypatch):
    result = run(app, monkeypatch, ['{"reply": "Done.", "document": "## Ranking\\n\\n1. A"}'])
    assert result.document == "## Ranking\n\n1. A"


def test_openrouter_stream_that_closes_without_finishing_is_an_error(monkeypatch):
    from app.llm import openrouter_provider as orp

    chunk = NS(usage=None, choices=[NS(finish_reason=None, delta=NS(content='{"reply": "x"', model_extra={}))])
    client = NS(chat=NS(completions=NS(create=lambda **kw: iter([chunk]))))
    monkeypatch.setattr(orp, "_client", lambda api_key: client)
    with pytest.raises(LLMError, match="closed before the response finished"):
        list(orp.stream(api_key="k", model="m", system_prompt="s", history=[], schema={}))
