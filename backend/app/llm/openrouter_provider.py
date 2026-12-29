"""OpenRouter adapter — OpenAI-compatible Chat Completions against
https://openrouter.ai/api/v1.

OpenRouter proxies many upstream providers behind one key and one API, so this
is the only adapter that isn't tied to a single vendor. Model IDs are
`upstream/model` slugs from https://openrouter.ai/models. Structured output uses
`response_format` json_schema.

Web search (Stage 2) is a separate research call first, like the Gemini
adapter. It used to be the `:online` suffix (OpenRouter's web plugin), which
runs exactly one search per request on a query the model never chooses — in
practice the last chat message. Opening Stage 2 sends the placeholder "Begin
Stage 2.", so the search came back with video-game wikis about "Stage 2"; a
later turn like "ok then" would have searched for that. `:online` is also
deprecated. Its replacement, the `openrouter:web_search` server tool, lets the
model write its own queries — but measured live, a request that also sets
`response_format` answers immediately and never searches. So:

1. Research: free-form, with the server tool, under the full stage prompt. The
   model decides what to look up from the motion, the previous stage's
   document and the user's latest message, and returns notes with sources.
2. Write: the usual structured call, with the notes handed over as the
   model's own previous turn. No tools, so `response_format` is honoured.

Unlike the Responses-API OpenAI adapter, this speaks plain Chat Completions:
the system prompt is the first message, and the JSON payload comes back as
`choices[0].message.content`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

from openai import APIStatusError, AuthenticationError, OpenAI

from .base import Generation, InvalidProviderKey, LLMError, Progress, Turn

_BASE_URL = "https://openrouter.ai/api/v1"
# Optional attribution headers OpenRouter uses for its dashboards.
_HEADERS = {"X-Title": "Rhetor", "HTTP-Referer": "https://rhetor.app"}


def _client(api_key: str) -> OpenAI:
    return OpenAI(api_key=api_key, base_url=_BASE_URL, default_headers=_HEADERS)


def _request(
    *,
    model: str,
    system_prompt: str,
    history: list[Turn],
    schema: dict,
    web_search: bool,
    max_tokens: int,
) -> dict:
    return {
        # Search, when wanted, has already happened in `_with_research`.
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            *({"role": t.role, "content": t.content} for t in history),
        ],
        "max_tokens": max_tokens,
        # `strict` is off deliberately: several OpenRouter routes accept the
        # schema but not strict mode, and the whole payload is json.loads()'d
        # afterwards regardless.
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "rhetor_turn", "strict": False, "schema": schema},
        },
        "extra_body": {
            # Only route to upstream providers that actually implement every
            # parameter we send — without this OpenRouter will happily hand
            # the request to a provider that ignores `response_format` /
            # `reasoning` and returns an empty or non-JSON completion.
            "provider": {"require_parameters": True},
            # Reasoning-capable routes (DeepSeek, and whatever `openrouter/free`
            # lands on) spend part of `max_tokens` on hidden chain-of-thought
            # before writing anything into `content`, and left alone that can
            # eat the whole budget: the turn ends with nothing in `reply` or
            # `document` at all.
            #
            # This used to be `{"max_tokens": 4000}`, but the upstream that
            # OpenRouter routes DeepSeek's `:online` (web search) traffic to
            # accepts that parameter and ignores it — measured live on a
            # Stage 2 turn: all 16,000 completion tokens went to reasoning,
            # `finish_reason: "length"`, no answer. `effort: "low"` is honoured
            # on the same route (same turn: 3,722 reasoning tokens, complete
            # answer, 36s instead of a 75s failure), and spends about what the
            # old cap intended. `max_tokens` is accepted here only so the
            # signature stays stable for callers.
            "reasoning": {"effort": "low"},
        },
    }


def _truncated_message(
    reason: str | None, *, answered: bool = True, reasoning_tokens: int | None = None
) -> str | None:
    """A specific, accurate message when generation stopped before finishing
    cleanly — distinct from a model that completed (`finish_reason: "stop"`)
    but produced text that doesn't parse. `"error"` means the routed upstream
    provider itself died partway through (observed in practice on a
    `:online` route: a full, valid response most calls, an `Unterminated
    string` JSONDecodeError on others, same model, same prompt — this is the
    routed backend failing mid-generation, not the model ignoring the
    schema), so retrying is the right suggestion, not switching models.
    """
    if reason == "length" and not answered:
        spent = f" ({reasoning_tokens:,} tokens)" if reasoning_tokens else ""
        return (
            f"The model used up its whole output limit thinking{spent} and was "
            "cut off before it wrote a reply. Nothing was saved — send your "
            "message again, or switch this motion to a different model."
        )
    if reason == "length":
        return (
            "The model hit its output limit partway through writing the reply, "
            "so it was cut off before it finished. Nothing was saved — try again, "
            "or ask for something shorter."
        )
    if reason == "error":
        return (
            "OpenRouter's routed provider failed partway through generating the "
            "response — this is usually transient. Try sending it again."
        )
    return None


def _reasoning_tokens(usage) -> int | None:
    details = getattr(usage, "completion_tokens_details", None) if usage else None
    return getattr(details, "reasoning_tokens", None) if details else None


def _translate_error(exc: Exception) -> LLMError:
    if isinstance(exc, AuthenticationError):
        return InvalidProviderKey("OpenRouter")
    if isinstance(exc, APIStatusError):
        return LLMError(f"OpenRouter returned {exc.status_code}: {exc.message}")
    return LLMError(f"OpenRouter error: {exc}")


RESEARCH_INSTRUCTION = """
Research the evidence needed for the work described above, before any of it is
written. Use the web_search tool: decide for yourself what to look up — the
motion's subject matter, the specific claims and mechanisms in the previous
stage's document, and anything the user's latest message asks for. Never search
for the chat message's wording itself (e.g. "Begin Stage 2"); search for the
real-world facts the arguments depend on. Run several focused searches rather
than one broad one.

Do not write the document yet. Produce research notes only: for each argument or
seed you found something on, the facts, figures, dates and precedents, each with
its source URL, and how confident the source makes you. Note explicitly where
you looked and found nothing solid.
""".strip()

#: Bounds on the research leg: searches it may run, results per search, and
#: tokens for its notes (the notes are an input, not the document).
RESEARCH_MAX_SEARCHES = 6
RESEARCH_RESULTS_PER_SEARCH = 5
RESEARCH_MAX_TOKENS = 12000

RESEARCH_FAILED = (
    "Web search could not be run for this turn. Write the document without "
    "external sources, and say so plainly in it: no Evidence item may cite or "
    "imply a source that was not actually retrieved."
)


def _sources(message) -> list[str]:
    """`- title: url` lines from the response's URL citations, de-duplicated."""
    seen: dict[str, str] = {}
    for a in getattr(message, "annotations", None) or []:
        cite = a.get("url_citation", a) if isinstance(a, dict) else getattr(a, "url_citation", a)
        get = cite.get if isinstance(cite, dict) else lambda k, d=None: getattr(cite, k, d)
        url = get("url")
        if url and url not in seen:
            seen[url] = get("title") or url
    return [f"- {title}: {url}" for url, title in seen.items()]


def _research(
    client: OpenAI, *, model: str, system_prompt: str, history: list[Turn]
) -> tuple[str, list[str]]:
    """The research leg: (notes, source lines). Never raises — a failed search
    must not lose the turn."""
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": f"{system_prompt}\n\n---\n\n{RESEARCH_INSTRUCTION}"},
                *({"role": t.role, "content": t.content} for t in history),
            ],
            max_tokens=RESEARCH_MAX_TOKENS,
            extra_body={
                "tools": [
                    {
                        "type": "openrouter:web_search",
                        "parameters": {
                            "max_results": RESEARCH_RESULTS_PER_SEARCH,
                            "max_uses": RESEARCH_MAX_SEARCHES,
                        },
                    }
                ],
                "reasoning": {"effort": "low"},
            },
        )
    except Exception:  # noqa: BLE001
        return RESEARCH_FAILED, []
    if not response.choices:
        return RESEARCH_FAILED, []
    message = response.choices[0].message
    notes = (message.content or "").strip()
    sources = _sources(message)
    if not notes and not sources:
        return RESEARCH_FAILED, []
    if sources:
        notes += "\n\nSources retrieved:\n" + "\n".join(sources)
    return notes, sources


def _with_research(
    client: OpenAI, *, model: str, system_prompt: str, history: list[Turn], web_search: bool,
    sources_out: list[str] | None = None,
) -> list[Turn]:
    """History for the writing call — with the research notes, if searching."""
    if not web_search:
        return history
    notes, sources = _research(client, model=model, system_prompt=system_prompt, history=history)
    if sources_out is not None:
        sources_out.extend(sources)
    # As the model's own prior turn, so it reads as research it just did
    # rather than as facts the user supplied.
    return [
        *history,
        Turn(role="assistant", content=f"Research notes from web search:\n\n{notes}"),
        Turn(role="user", content="Now write the reply and document, using those findings."),
    ]


def _sources_status(sources: list[str]) -> str:
    if not sources:
        return "Web search found nothing usable"
    domains: list[str] = []
    for line in sources:
        host = line.rsplit("://", 1)[-1].split("/", 1)[0].removeprefix("www.")
        if host and host not in domains:
            domains.append(host)
    shown = ", ".join(domains[:4]) + (f" and {len(domains) - 4} more" if len(domains) > 4 else "")
    noun = "source" if len(sources) == 1 else "sources"
    return f"Read {len(sources)} {noun} — {shown}"


def generate(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    history: list[Turn],
    schema: dict,
    web_search: bool = False,
    max_tokens: int = 16000,
) -> Generation:
    client = _client(api_key)
    kwargs = _request(
        model=model,
        system_prompt=system_prompt,
        history=_with_research(
            client, model=model, system_prompt=system_prompt, history=history,
            web_search=web_search,
        ),
        schema=schema,
        web_search=web_search,
        max_tokens=max_tokens,
    )
    try:
        response = client.chat.completions.create(**kwargs)
    except Exception as exc:  # noqa: BLE001 - re-raised as our own error type
        raise _translate_error(exc) from exc

    if not response.choices:
        raise LLMError("OpenRouter returned no choices.")
    choice = response.choices[0]
    text = (choice.message.content or "").strip()
    reason = getattr(choice, "finish_reason", None)
    if not text:
        message = _truncated_message(
            reason, answered=False, reasoning_tokens=_reasoning_tokens(response.usage)
        ) or (
            "OpenRouter returned an empty response. The routed provider may not "
            "support structured output for this model — try a different model."
        )
        raise LLMError(message)

    try:
        return Generation.from_payload(json.loads(text))
    except json.JSONDecodeError as exc:
        message = _truncated_message(reason) or (
            "OpenRouter returned text that was not valid JSON — the routed "
            "provider likely ignored the response format. Try a different model."
        )
        raise LLMError(message) from exc


def stream(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    history: list[Turn],
    schema: dict,
    web_search: bool = False,
    max_tokens: int = 16000,
) -> Iterator[str]:
    """Yield the response JSON as it is written, with `Progress` items for the
    research step and the model's reasoning interleaved."""
    client = _client(api_key)
    sources: list[str] = []
    if web_search:
        yield Progress("status", "Searching the web")
    researched = _with_research(
        client, model=model, system_prompt=system_prompt, history=history,
        web_search=web_search, sources_out=sources,
    )
    if web_search:
        yield Progress("status", _sources_status(sources))
    kwargs = _request(
        model=model,
        system_prompt=system_prompt,
        history=researched,
        schema=schema,
        web_search=web_search,
        max_tokens=max_tokens,
    )
    reason: str | None = None
    usage = None
    answered = False
    try:
        for chunk in client.chat.completions.create(
            **kwargs, stream=True, stream_options={"include_usage": True}
        ):
            if getattr(chunk, "usage", None):
                usage = chunk.usage
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            if choice.finish_reason:
                reason = choice.finish_reason
            # OpenRouter streams reasoning models' thinking as `reasoning`
            # (DeepSeek's starts within a second; the answer can be a minute
            # behind it). Shown live so a long turn isn't a silent wait.
            thinking = (getattr(choice.delta, "model_extra", None) or {}).get("reasoning")
            if thinking:
                yield Progress("thinking", thinking)
            delta = choice.delta.content
            if delta:
                answered = True
                yield delta
    except Exception as exc:  # noqa: BLE001 - re-raised as our own error type
        raise _translate_error(exc) from exc

    # A cut-off stream is always incomplete JSON, so say *why* rather than
    # letting the caller report the vague "ended before anything usable".
    message = _truncated_message(
        reason, answered=answered, reasoning_tokens=_reasoning_tokens(usage)
    )
    if message:
        raise LLMError(message)
    if answered and reason is None:
        # The stream closed without ever saying it was finished.
        raise LLMError(
            "The connection to the model closed before the response finished. "
            "Nothing was saved — try again."
        )
