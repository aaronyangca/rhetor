"""The AI Agent Core.

No orchestration framework — one thin adapter over the two provider SDKs, as
laid out in webapp-design.md § Decision Engine. Conversation history lives in
the ChatMessage table and is converted to provider format immediately before
the call.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

from flask import current_app

from .. import crypto
from ..models import Motion, User
from . import anthropic_provider, catalogue, gemini_provider, openai_provider, openrouter_provider
from .base import Generation, InvalidProviderKey, LLMError, Progress, Turn, unescape_literal_escapes
from .streaming import StructuredStreamParser
from .tracing import traced_generation
from .prompts import ADVANCE_INSTRUCTIONS, FIRST_TURN_INSTRUCTIONS, system_prompt
from .schemas import ADVANCE_SCHEMA, FIRST_TURN_SCHEMA, TURN_SCHEMA

# Stage 2's Evidence field needs real-world facts and precedents, so search is
# enabled there and nowhere else — Stage 1 is ideation and Stage 3 is ranking
# what already exists.
WEB_SEARCH_STAGES = {2}

# Bound at import, not inside the request. Importing a provider SDK lazily put
# several seconds of module loading — and the .pyc writes that go with it —
# inside the first generation call, where the dev server's reloader can see
# them and restart mid-request.
PROVIDER_IMPLS = {
    "openai": openai_provider,
    "anthropic": anthropic_provider,
    "gemini": gemini_provider,
    "openrouter": openrouter_provider,
}


def _provider_key(user: User, provider: str) -> str:
    ciphertext = user.encrypted_key_for(provider)
    if not ciphertext:
        raise LLMError(
            f"No {provider} API key on file. Add one in account settings before "
            f"using this motion.",
            status=400,
        )
    return crypto.decrypt(ciphertext)


def _max_tokens(provider: str) -> int:
    if provider == "openrouter":
        return current_app.config["OPENROUTER_MAX_TOKENS"]
    return current_app.config["LLM_MAX_TOKENS"]


def _model_for(motion: Motion) -> str:
    return catalogue.resolve(motion.provider, motion.model)


def generate(
    *,
    user: User,
    provider: str,
    model: str,
    system: str,
    history: list[Turn],
    schema: dict,
    web_search: bool = False,
) -> Generation:
    """`generate(provider, model, system_prompt, history, schema) -> {reply, document}`."""
    impl = PROVIDER_IMPLS.get(provider)
    if impl is None:
        raise LLMError(f"Unknown provider '{provider}'", status=400)

    max_tokens = _max_tokens(provider)
    with traced_generation(
        name="llm.generate",
        provider=provider,
        model=model,
        system=system,
        history=history,
        web_search=web_search,
        max_tokens=max_tokens,
        user_id=str(user.id),
    ) as obs:
        try:
            result = impl.generate(
                api_key=_provider_key(user, provider),
                model=model,
                system_prompt=system,
                history=history,
                schema=schema,
                web_search=web_search,
                max_tokens=max_tokens,
            )
        except Exception as exc:
            obs.update(level="ERROR", status_message=str(exc))
            raise
        obs.update(output=result.raw)
        return result


def _history_for_stage(motion: Motion, stage: int) -> list[Turn]:
    """Chat history for the current stage only — stages don't share threads."""
    return [Turn(role=m.role, content=m.content) for m in motion.messages_for_stage(stage)]


def turn_context(motion: Motion, stage: int) -> dict:
    """Everything one conversational turn needs, independent of how it is sent.

    Assumes the user's new message has already been appended to the motion.
    """
    first_turn = not motion.is_started

    system = system_prompt(stage, motion_text=motion.motion_text, position=motion.position)
    notes = _debater_notes(motion, stage)
    if notes:
        system += "\n\n---\n\n" + notes
    system += "\n\n---\n\n" + (
        FIRST_TURN_INSTRUCTIONS if first_turn else _document_context(motion, stage)
    )

    return {
        "user": motion.user,
        "provider": motion.provider,
        "model": _model_for(motion),
        "system": system,
        "history": _history_for_stage(motion, stage),
        "schema": (
            FIRST_TURN_SCHEMA
            if first_turn
            else TURN_SCHEMA
            if motion.document(stage)
            else ADVANCE_SCHEMA  # nothing to edit yet: write it whole
        ),
        "web_search": stage in WEB_SEARCH_STAGES,
    }


def run_turn(motion: Motion, stage: int) -> Generation:
    """One conversational turn, buffered: call once, return the whole result."""
    return generate(**turn_context(motion, stage))


def advance_context(motion: Motion, to_stage: int) -> dict:
    """Everything needed to open `to_stage` from the finalized previous one.

    Any chat history that already exists for the target stage is included, so a
    user who has been here before doesn't lose their earlier refinement
    discussion when the document is regenerated.
    """
    previous = motion.document(to_stage - 1) or ""

    system = system_prompt(to_stage, motion_text=motion.motion_text, position=motion.position)
    system += f"\n\n---\n\n## Stage {to_stage - 1} output (final)\n\n{previous}"
    notes = _debater_notes(motion, to_stage)
    if notes:
        system += "\n\n---\n\n" + notes
    system += f"\n\n---\n\n{ADVANCE_INSTRUCTIONS}"

    history = _history_for_stage(motion, to_stage)
    if not history:
        history = [Turn(role="user", content=f"Begin Stage {to_stage}.")]

    return {
        "user": motion.user,
        "provider": motion.provider,
        "model": _model_for(motion),
        "system": system,
        "history": history,
        "schema": ADVANCE_SCHEMA,
        "web_search": to_stage in WEB_SEARCH_STAGES,
    }


def run_advance(motion: Motion, to_stage: int) -> Generation:
    """Buffered variant of `advance_context`."""
    return generate(**advance_context(motion, to_stage))


#: Providers that can stream a *searching* turn. The other two providers in
#: PROVIDER_IMPLS cannot, for reasons specific to each: Gemini has to run
#: research as a separate ungrounded-then-grounded pair (nothing to stream
#: during that first leg), and Anthropic cannot force the submit tool while
#: search is available (streaming depends on forcing it). OpenRouter's
#: research leg runs before either generate() or stream(), and the document
#: then streams as usual — the page shows "working" through the research.
#: OpenAI's stream() already filters web-search-progress events down to just the output-text deltas,
#: so it should work the same way, but that path hasn't been exercised live.
SEARCH_CAPABLE_STREAMING_PROVIDERS = {"openrouter"}


def supports_streaming(provider: str, *, web_search: bool) -> bool:
    """Whether a turn can be streamed, given what it needs.

    Non-searching stages can stream on any provider. Searching stages sit
    silent through the research/search leg on most providers, so those take
    the buffered path — except the ones in SEARCH_CAPABLE_STREAMING_PROVIDERS,
    which have nothing structural stopping them from streaming through search
    too.
    """
    if provider not in PROVIDER_IMPLS:
        return False
    return not web_search or provider in SEARCH_CAPABLE_STREAMING_PROVIDERS


_WRITING = {"reply": "Writing the reply", "document": "Writing the document"}


def _needs_document(schema: dict) -> bool:
    """Opening a stage must produce its document; a first turn may legitimately
    return an empty one (it is asking for the motion or position)."""
    return "title" not in schema.get("properties", {})
_EDITING = "Editing the document"


def stream_generation(
    *,
    user: User,
    provider: str,
    model: str,
    system: str,
    history: list[Turn],
    schema: dict,
    web_search: bool = False,
) -> Iterator[tuple[str, str, Generation | None]]:
    """Run a turn, yielding `(field, delta, result)` as the answer is written.

    Every tuple but the last carries a text delta for `reply` or `document`,
    a `thinking` delta, or a `status` label (which replaces the previous one),
    and a null result; the final one carries the assembled Generation. Callers
    persist on that last tuple, so a stream that dies partway writes nothing.
    """
    impl = PROVIDER_IMPLS.get(provider)
    if impl is None:
        raise LLMError(f"Unknown provider '{provider}'", status=400)

    max_tokens = _max_tokens(provider)
    parser = StructuredStreamParser()
    raw: list[str] = []
    status = ""
    edit_turn = "edits" in schema.get("properties", {})

    with traced_generation(
        name="llm.stream_generation",
        provider=provider,
        model=model,
        system=system,
        history=history,
        web_search=web_search,
        max_tokens=max_tokens,
        user_id=str(user.id),
    ) as obs:
        try:
            for chunk in impl.stream(
                api_key=_provider_key(user, provider),
                model=model,
                system_prompt=system,
                history=history,
                schema=schema,
                web_search=web_search,
                max_tokens=max_tokens,
            ):
                if isinstance(chunk, Progress):
                    if chunk.kind == "thinking" and status != "Thinking":
                        status = "Thinking"
                        yield "status", status, None
                    yield chunk.kind, chunk.text, None
                    if chunk.kind == "status":
                        status = chunk.text
                    continue
                raw.append(chunk)
                for field, delta in parser.feed(chunk):
                    label = _WRITING.get(field)
                    if label and status != label:
                        status = label
                        yield "status", status, None
                    yield field, delta, None
                if edit_turn and "reply" in parser.finished and status != _EDITING:
                    # The edits come after the reply and aren't streamed as
                    # text; say what the remaining wait is for.
                    status = _EDITING
                    yield "status", status, None

            # A field that was started but never closed is a cut-off answer,
            # whatever the provider reported. This used to fall through to the
            # streamed text: a Stage 3 stream that simply stopped ~1,400
            # characters in (no error, no length limit) was saved as the
            # finished document, cut off mid-sentence.
            cut = [f for f in ("reply", "document") if parser.values[f] and f not in parser.finished]
            if cut:
                what = "the document" if "document" in cut else "the reply"
                raise LLMError(
                    f"The response stopped partway through {what} — the model's "
                    f"stream ended before it finished. Nothing was saved — try again."
                )
            if "reply" not in parser.finished and "document" not in parser.finished:
                raise LLMError("The response ended before anything usable arrived.")
            if "document" in schema.get("properties", {}) and "document" not in parser.finished and _needs_document(schema):
                raise LLMError(
                    "The response ended without the document. Nothing was saved — try again."
                )

            # Parse the whole payload for the fields the incremental pass
            # ignores (title, motionText, position); fall back to the streamed
            # values if the JSON turned out to be malformed.
            try:
                payload = json.loads("".join(raw))
            except json.JSONDecodeError:
                if "edits" in schema.get("properties", {}):
                    # The edits only exist in the parsed JSON; without it the
                    # turn would quietly change nothing.
                    raise LLMError(
                        "The model's response was malformed, so its edits couldn't "
                        "be read. Nothing was changed — send your message again."
                    )
                payload = {}

            payload.setdefault("reply", parser.values["reply"])
            payload.setdefault("document", parser.values["document"])
            result = Generation.from_payload(payload)
        except GeneratorExit:
            # The consumer stopped reading partway (the turn was cancelled).
            # Not an Exception subclass, so without this the observation would
            # close as an ordinary, error-free generation with no output — which
            # reads in Langfuse as if the model answered and Rhetor lost it.
            obs.update(
                level="WARNING",
                status_message="Stopped before the response finished (cancelled).",
                output={
                    "raw_chars_received": len("".join(raw)),
                    "fields_finished": sorted(parser.finished),
                    "partial_reply": parser.values["reply"],
                },
            )
            raise
        except Exception as exc:
            # The one case most worth seeing in a trace: content arrived but
            # neither field ever closed (a reasoning model burning its whole
            # budget on hidden chain-of-thought) vs. nothing arriving at all.
            obs.update(
                level="ERROR",
                status_message=str(exc),
                output={
                    "raw_chars_received": len("".join(raw)),
                    "fields_finished": sorted(parser.finished),
                },
            )
            raise

        obs.update(output=result.raw)
        yield "", "", result


#: Cap on carried-over debater notes. Generous — debaters' messages are short —
#: but bounded so a very long earlier chat can't crowd out the documents.
DEBATER_NOTES_MAX_CHARS = 12000


def _debater_notes(motion: Motion, stage: int) -> str:
    """The debater's own messages from every stage before `stage`.

    Each stage keeps its own chat thread, and only the previous stage's
    *document* carries forward on its own. Anything the debater asked for that
    the document didn't capture — an angle to run, one to avoid, a framing
    preference — would otherwise be lost at each stage boundary. Only their
    messages are carried, not Rhetor's replies: the replies mostly restate what
    is already in the document.
    """
    sections: list[str] = []
    for earlier in range(1, stage):
        said = [
            m.content.strip()
            for m in motion.messages_for_stage(earlier)
            if m.role == "user" and m.content.strip()
        ]
        if said:
            quoted = "\n\n".join(
                "\n".join(f"> {line}" for line in text.splitlines()) for text in said
            )
            sections.append(f"### Stage {earlier}\n\n{quoted}")
    if not sections:
        return ""

    body = "\n\n".join(sections)
    if len(body) > DEBATER_NOTES_MAX_CHARS:
        # Keep the most recent material; it is the most likely to still apply.
        body = "[…earlier messages omitted…]\n\n" + body[-DEBATER_NOTES_MAX_CHARS:]

    return (
        "## What the debater said in earlier stages\n\n"
        "Their own messages from earlier stages' chats, oldest first. These carry "
        "their intentions — angles to run or avoid, framing, priorities — which "
        "the documents may not fully reflect. Honour them wherever they still "
        "apply to this stage; where two conflict, the later one wins.\n\n"
        f"{body}"
    )


def _document_context(motion: Motion, stage: int) -> str:
    current = motion.document(stage)
    if not current:
        return (
            f"## This turn\n\nThere is no Stage {stage} document yet. Produce the "
            f"first one."
        )
    return (
        f"## Current Stage {stage} document\n\n{current}\n\n"
        f"## This turn\n\n"
        f"Never rewrite this document. Change it only through `edits`: each "
        f"edit copies an exact passage from the document above into `find` and "
        f"gives its replacement in `replace` (empty `replace` deletes; empty "
        f"`find` appends at the end). Keep every edit as small as the request "
        f"allows — the seed, field or line concerned, not its whole section — "
        f"and make `find` long enough to occur only once. Everything you do not "
        f"edit stays exactly as it is, so never re-type unchanged text. If "
        f"removing or adding an item shifts numbering or a count line, edit "
        f"those lines too.\n\n"
        f"If the message asks for no change — an acknowledgement like \"ok "
        f"then\", a question, discussion — return an empty `edits` list. Either "
        f"way, say in `reply` briefly what you changed, or answer the question; "
        f"don't summarise the document."
    )


__all__ = [
    "Generation",
    "InvalidProviderKey",
    "LLMError",
    "Turn",
    "advance_context",
    "generate",
    "run_advance",
    "run_turn",
    "stream_generation",
    "supports_streaming",
    "turn_context",
]
