"""OpenRouter streams that stop early must say why, not 'nothing usable'."""

from types import SimpleNamespace as NS

import pytest

from app.llm import openrouter_provider as orp
from app.llm.base import LLMError, Turn


def chunk(content=None, finish=None):
    return NS(usage=None, choices=[NS(finish_reason=finish, delta=NS(content=content))])


def usage_chunk(reasoning_tokens):
    details = NS(reasoning_tokens=reasoning_tokens)
    return NS(usage=NS(completion_tokens_details=details), choices=[])


def fake_client(monkeypatch, chunks, seen=None):
    def create(**kwargs):
        if seen is not None:
            seen.update(kwargs)
        return iter(chunks)

    client = NS(chat=NS(completions=NS(create=create)))
    monkeypatch.setattr(orp, "_client", lambda api_key: client)


def run(**overrides):
    args = dict(
        api_key="k",
        model="deepseek/deepseek-v4.1-flash",
        system_prompt="s",
        history=[Turn(role="user", content="ok then")],
        schema={},
        web_search=False,
    )
    args.update(overrides)
    return "".join(c for c in orp.stream(**args) if isinstance(c, str))


def test_thinking_that_uses_the_whole_budget_is_named(monkeypatch):
    fake_client(monkeypatch, [chunk(finish="length"), usage_chunk(16000)])

    with pytest.raises(LLMError) as err:
        run()
    assert "thinking (16,000 tokens)" in err.value.message
    assert "before it wrote a reply" in err.value.message


def test_a_reply_cut_off_partway_is_named(monkeypatch):
    fake_client(monkeypatch, [chunk('{"reply": "Half a'), chunk(finish="length")])

    with pytest.raises(LLMError) as err:
        run()
    assert "partway through writing the reply" in err.value.message


def test_a_clean_finish_passes_through(monkeypatch):
    fake_client(monkeypatch, [chunk('{"reply": "ok"}'), chunk(finish="stop")])
    assert run() == '{"reply": "ok"}'


def test_reasoning_is_limited_by_effort_not_a_token_cap(monkeypatch):
    """The token cap is ignored on the :online route; effort is honoured."""
    seen = {}
    fake_client(monkeypatch, [chunk("{}", finish="stop")], seen)
    run()
    assert seen["extra_body"]["reasoning"] == {"effort": "low"}


def test_openrouter_gets_a_ceiling_big_enough_for_stage_2(app):
    from app.llm import _max_tokens

    with app.app_context():
        assert _max_tokens("openrouter") >= 64000
        assert _max_tokens("openai") == app.config["LLM_MAX_TOKENS"]


def research_client(monkeypatch, calls, research):
    """First call is the research leg (non-streaming); the second writes."""

    def create(**kwargs):
        calls.append(kwargs)
        if not kwargs.get("stream"):
            return research(kwargs)
        return iter([chunk('{"reply": "r", "document": "d"}', finish="stop")])

    client = NS(chat=NS(completions=NS(create=create)))
    monkeypatch.setattr(orp, "_client", lambda api_key: client)


def test_search_is_a_research_call_whose_notes_feed_the_document(monkeypatch):
    calls = []
    found = NS(
        content="Bolivia became a BRICS partner on 1 Jan 2025.",
        annotations=[{"type": "url_citation", "url_citation": {"url": "https://ex.org/a", "title": "Ex"}}],
    )
    research_client(monkeypatch, calls, lambda kw: NS(choices=[NS(message=found)]))

    run(web_search=True, history=[Turn(role="user", content="Begin Stage 2.")])

    research, write = calls
    # The model searches with its own queries: the server tool, not `:online`.
    assert research["extra_body"]["tools"][0]["type"] == "openrouter:web_search"
    assert "response_format" not in research
    assert ":online" not in research["model"] and ":online" not in write["model"]
    # The writing call is structured, has no tools, and sees the notes + sources.
    assert "tools" not in write["extra_body"]
    notes = write["messages"][-2]
    assert notes["role"] == "assistant"
    assert "Bolivia became a BRICS partner" in notes["content"]
    assert "https://ex.org/a" in notes["content"]


def test_a_failed_search_still_writes_the_document_and_says_so(monkeypatch):
    calls = []

    def boom(kw):
        raise RuntimeError("search down")

    research_client(monkeypatch, calls, boom)
    assert run(web_search=True) == '{"reply": "r", "document": "d"}'
    assert orp.RESEARCH_FAILED in calls[-1]["messages"][-2]["content"]


def test_no_search_means_a_single_call(monkeypatch):
    calls = []
    research_client(monkeypatch, calls, lambda kw: None)
    run(web_search=False)
    assert len(calls) == 1


def test_thinking_and_search_steps_are_reported_as_progress(monkeypatch):
    from app.llm.base import Progress

    calls = []
    found = NS(content="notes", annotations=[{"url_citation": {"url": "https://www.reuters.com/x", "title": "R"}}])
    research_client(monkeypatch, calls, lambda kw: NS(choices=[NS(message=found)]))
    thinking = NS(usage=None, choices=[NS(finish_reason=None, delta=NS(content=None, model_extra={"reasoning": "Hmm, "}))])
    real_create = orp._client("k").chat.completions.create

    def create(**kw):
        out = real_create(**kw)
        return iter([thinking, *out]) if kw.get("stream") else out

    monkeypatch.setattr(orp, "_client", lambda api_key: NS(chat=NS(completions=NS(create=create))))
    items = list(orp.stream(api_key="k", model="m", system_prompt="s", history=[], schema={}, web_search=True))
    progress = [(i.kind, i.text) for i in items if isinstance(i, Progress)]
    assert progress == [
        ("status", "Searching the web"),
        ("status", "Read 1 source — reuters.com"),
        ("thinking", "Hmm, "),
    ]
