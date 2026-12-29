"""Motions — the core loop: create, converse, advance, export."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone

from flask import Blueprint, Response, jsonify, stream_with_context
from flask_login import current_user, login_required
from sqlalchemy import delete, exists, select

from .. import generation, llm
from ..llm.edits import apply_edits
from ..errors import ApiError
from ..llm import catalogue
from ..extensions import db
from ..models import PROVIDERS, ChatMessage, Motion
from ..security import body, one_of, required_str
from ..serializers import message_json, motion_json, motion_summary_json

bp = Blueprint("motions", __name__, url_prefix="/api/motions")

OPENING_MESSAGE = (
    "Let's build your case. What's the motion, and which position are you "
    "preparing — OG, OO, CG, or CO?"
)


def _get_motion(motion_id: uuid.UUID) -> Motion:
    motion = db.session.get(Motion, motion_id)
    # 404 rather than 403 for someone else's motion, so ids aren't probeable.
    if motion is None or motion.user_id != current_user.id:
        raise ApiError("Motion not found", 404)
    return motion


def _add_message(motion: Motion, stage: int, role: str, content: str) -> ChatMessage:
    message = ChatMessage(motion=motion, stage=stage, role=role, content=content)
    db.session.add(message)
    return message


def _invalidate_later_stages(motion: Motion, from_stage: int) -> None:
    """Editing a stage's document invalidates every stage built on top of it.

    Chat history for those stages is deliberately kept — re-advancing feeds it
    back in, so prior refinement discussion isn't lost.
    """
    for stage in range(from_stage + 1, 4):
        motion.set_document(stage, None)
    if motion.current_stage > from_stage:
        motion.current_stage = from_stage


TITLE_MAX = 60

# Words that describe the process or a single stage, not the debate topic. A
# model occasionally leaks one into the title (e.g. "... Seeds"); the title is
# fixed for the motion's life, so strip a trailing one.
_STAGE_WORDS = re.compile(
    r"[ \-–—]+(seeds?|bench|shortlist|pool|scoring|ranking|ideas?|drafts?"
    r"|case\s*file)\s*(\([A-Z]{2}\))?\s*$",
    re.IGNORECASE,
)
# A position belongs in a trailing "(OG)", never as a leading "OG — ...".
_LEAD_POSITION = re.compile(r"^(OG|OO|CG|CO)\s*[-–—:]\s*", re.IGNORECASE)


def _clamp_title(title: str) -> str:
    """Hold the model to the format the schema asks for.

    The format itself is the schema's job; this enforces the parts a model
    reliably gets wrong — overrunning the length, appending a stage word,
    leading with the position — and cuts at a word boundary so a truncated
    title still reads as words.
    """
    title = " ".join(title.split())
    title = _LEAD_POSITION.sub("", title)
    stripped = _STAGE_WORDS.sub(lambda m: f" {m.group(2)}" if m.group(2) else "", title)
    title = stripped.strip() or title
    if len(title) <= TITLE_MAX:
        return title
    head = title[:TITLE_MAX].rsplit(" ", 1)[0].rstrip(" ,;:-—")
    return f"{head or title[:TITLE_MAX]}…"


_POSITION_NAMES = {
    "OG": "opening government",
    "OO": "opening opposition",
    "CG": "closing government",
    "CO": "closing opposition",
}


def _user_named_position(motion: Motion, position: str) -> bool:
    """Whether the user actually wrote `position` — not just the model saying so.

    The model is told not to guess, but a guessed position is saved for good and
    then presented to every later turn as settled, so it is checked here too.
    """
    name = _POSITION_NAMES.get(position)
    if name is None:
        return False
    pattern = re.compile(rf"\b{position}\b|{name}", re.IGNORECASE)
    return any(
        pattern.search(m.content) for m in motion.messages_for_stage(1) if m.role == "user"
    )


def _apply_turn(motion: Motion, stage: int, result) -> ChatMessage:
    """Fold one generation into the motion. Shared by both send paths."""
    if result.title and motion.title == "New motion":
        motion.title = _clamp_title(result.title)
    if result.motion_text and not motion.motion_text:
        motion.motion_text = result.motion_text
    if result.position and not motion.position and _user_named_position(motion, result.position):
        motion.position = result.position

    if result.edits is not None:
        # A chat turn: targeted edits to the stored document, all or none.
        if result.edits:
            revised = apply_edits(motion.document(stage) or "", result.edits)
            if revised != motion.document(stage):
                motion.set_document(stage, revised)
                _invalidate_later_stages(motion, stage)
    elif result.document and result.document.strip():
        motion.set_document(stage, result.document)
        _invalidate_later_stages(motion, stage)

    assistant_message = _add_message(motion, stage, "assistant", result.reply)
    motion.updated_at = datetime.now(timezone.utc)
    return assistant_message


#: An empty motion (no message from the user) untouched for this long is
#: deleted. The page deletes one as soon as you leave it; this catches the ones
#: left open when a tab was closed.
EMPTY_MOTION_TTL = timedelta(hours=6)


def _sweep_empty_motions() -> None:
    has_user_message = exists().where(
        ChatMessage.motion_id == Motion.id, ChatMessage.role == "user"
    )
    result = db.session.execute(
        delete(Motion)
        .where(
            Motion.user_id == current_user.id,
            Motion.generation_id.is_(None),
            Motion.updated_at < datetime.now(timezone.utc) - EMPTY_MOTION_TTL,
            ~has_user_message,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount:
        db.session.commit()


@bp.get("")
@login_required
def list_motions():
    _sweep_empty_motions()
    motions = db.session.scalars(
        select(Motion).where(Motion.user_id == current_user.id).order_by(Motion.updated_at.desc())
    ).all()
    return jsonify([motion_summary_json(m) for m in motions])


def _check_model(provider: str, model: object) -> str | None:
    """Validate an optional model choice against the provider's catalogue."""
    if model is None:
        return None
    if not isinstance(model, str) or not catalogue.is_valid(provider, model):
        raise ApiError(
            f"'{model}' is not a model available for {provider}.", 422, code="unknown_model"
        )
    return model


def _last_model_used(provider: str) -> str | None:
    """The model on the user's most recently touched motion for `provider`,
    if it is still in the catalogue."""
    model = db.session.scalar(
        select(Motion.model)
        .where(
            Motion.user_id == current_user.id,
            Motion.provider == provider,
            Motion.model.is_not(None),
        )
        .order_by(Motion.updated_at.desc())
        .limit(1)
    )
    return model if model and catalogue.is_valid(provider, model) else None


@bp.post("")
@login_required
def create_motion():
    data = body()
    provider = one_of(data, "provider", PROVIDERS)
    model = _check_model(provider, data.get("model"))

    if not current_user.encrypted_key_for(provider):
        raise ApiError(
            f"Add your {provider} API key in account settings before creating a motion.",
            400,
        )

    # Unless one is given, start on the model the user last chose for this
    # provider — picking a model once shouldn't have to be repeated for every
    # new motion. With no history it stays unset and resolves to the
    # provider default at call time.
    if model is None:
        model = _last_model_used(provider)

    motion = Motion(
        user=current_user,
        provider=provider,
        model=model,
        title="New motion",
        current_stage=1,
    )
    db.session.add(motion)
    # The AI speaks first, asking for the motion and position — there is no
    # separate creation form.
    _add_message(motion, 1, "assistant", OPENING_MESSAGE)
    db.session.commit()

    return jsonify(motion_json(motion)), 201


@bp.get("/<uuid:motion_id>")
@login_required
def get_motion(motion_id: uuid.UUID):
    motion = _get_motion(motion_id)
    generation.reap_if_stale(motion)
    payload = motion_json(motion)
    if motion.generation_error:
        # Shown once: the page reports it, then it's gone.
        motion.generation_error = None
        db.session.commit()
    return jsonify(payload)


@bp.patch("/<uuid:motion_id>")
@login_required
def update_motion(motion_id: uuid.UUID):
    motion = _get_motion(motion_id)
    data = body()

    if "title" in data:
        motion.title = required_str(data, "title", max_length=200)

    # Switching model mid-motion is allowed: it only affects the next call, and
    # a user who starts on a cheap model may well want to finish on a better one.
    if "model" in data:
        motion.model = _check_model(motion.provider, data["model"])

    if "currentStage" in data:
        stage = data["currentStage"]
        if stage not in (1, 2, 3):
            raise ApiError("'currentStage' must be 1, 2, or 3", 422)
        if stage > motion.current_stage:
            # Forward moves happen one stage at a time, and only from a stage
            # that has actually produced something to build on. This is the
            # lightweight path the user takes by typing "move to stage N" — it
            # just switches the stage; the next message generates the document.
            # `/advance` is the other path, which generates it up front.
            if stage != motion.current_stage + 1:
                raise ApiError("Move forward one stage at a time.", 409)
            if motion.document(motion.current_stage) is None:
                raise ApiError(
                    f"Stage {motion.current_stage} has nothing to build on yet — "
                    f"work on it a little first.",
                    409,
                )
        motion.current_stage = stage

    db.session.commit()
    return jsonify(motion_summary_json(motion))


@bp.delete("/<uuid:motion_id>")
@login_required
def delete_motion(motion_id: uuid.UUID):
    db.session.delete(_get_motion(motion_id))
    db.session.commit()
    return "", 204


def _begin_turn(motion: Motion, content: str) -> tuple[int, ChatMessage]:
    """Store the user's message for a new turn, refusing while one is running."""
    generation.reap_if_stale(motion)
    if generation.is_running(motion):
        raise ApiError("Rhetor is still working on the last message.", 409, code="busy")
    stage = motion.current_stage
    user_message = _add_message(motion, stage, "user", content)
    db.session.flush()
    return stage, user_message


def _begin_advance(motion: Motion) -> int:
    generation.reap_if_stale(motion)
    if generation.is_running(motion):
        raise ApiError("Rhetor is still working on the last message.", 409, code="busy")
    current = motion.current_stage
    # Sitting on a stage that was switched to but never generated (e.g. an
    # older "move to stage N" that only changed the stage number): generate
    # *this* stage from the finished one before it, rather than skipping on.
    if current > 1 and not motion.document(current) and motion.document(current - 1):
        return current
    if current >= 3:
        raise ApiError("Stage 3 is the final stage", 409)
    if not motion.document(current):
        raise ApiError(
            f"Stage {current} has no document yet — work on it before advancing.", 409
        )
    return current + 1


def _await(job: generation.Job) -> dict:
    """Block until a buffered job finishes; return its motion JSON or raise."""
    event, data = "cancelled", {}
    for event, data in generation.listen(job):
        pass
    if event == "done":
        return data["motion"]
    if event == "error":
        generation.consume_error(job.motion_id)
        raise ApiError(data["message"], 502, code="provider_error")
    raise ApiError("Generation cancelled.", 409, code="cancelled")


@bp.post("/<uuid:motion_id>/messages")
@login_required
def send_message(motion_id: uuid.UUID):
    motion = _get_motion(motion_id)
    content = required_str(body(), "content", max_length=20000)
    stage, user_message = _begin_turn(motion, content)
    job = generation.start(
        motion, kind="turn", stage=stage, user_message_id=user_message.id, streaming=False
    )
    payload = _await(job)
    return jsonify(
        {
            "userMessage": next(m for m in payload["messages"] if m["id"] == str(job.user_message_id)),
            "assistantMessage": payload["messages"][-1],
            "motion": payload,
        }
    )


@bp.post("/<uuid:motion_id>/advance")
@login_required
def advance_stage(motion_id: uuid.UUID):
    motion = _get_motion(motion_id)
    target = _begin_advance(motion)
    job = generation.start(
        motion, kind="advance", stage=target, user_message_id=None, streaming=False
    )
    return jsonify(_await(job))


@bp.post("/<uuid:motion_id>/cancel")
@login_required
def cancel_generation(motion_id: uuid.UUID):
    """Stop the in-flight turn and drop the message it was answering."""
    generation.cancel(_get_motion(motion_id))
    return jsonify(motion_json(_get_motion(motion_id)))


def apply_generation(motion: Motion, kind: str, stage: int, result) -> None:
    """Fold a finished generation into the motion (called by the job)."""
    if kind == "advance":
        motion.set_document(stage, result.document)
        motion.current_stage = stage
        _add_message(motion, stage, "assistant", result.reply)
        motion.updated_at = datetime.now(timezone.utc)
    else:
        _apply_turn(motion, stage, result)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _relay(job: generation.Job):
    """Forward a job's frames as SSE. Disconnecting leaves the job running."""
    for event, data in generation.listen(job):
        if event == "cancelled":
            data = {"message": "Generation cancelled.", "code": "cancelled"}
            event = "error"
        yield _sse(event, data)
        if event == "error" and data.get("code") != "cancelled":
            # Resuming past the yield means the frame was written, so the
            # client has the error; don't also show it on its next load.
            generation.consume_error(job.motion_id)
            db.session.remove()


def _stream_response(generator):
    """Wrap a generator as an SSE response."""
    return Response(
        stream_with_context(generator),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # don't let a proxy sit on the chunks
            "Connection": "keep-alive",
        },
    )


@bp.post("/<uuid:motion_id>/messages/stream")
@login_required
def send_message_streaming(motion_id: uuid.UUID):
    """Same contract as `send_message`, delivered as Server-Sent Events.

    `reply` streams first and `document` second — that is the schema's field
    order — then a final `done` frame carries the persisted motion. The turn
    runs as a background job (app/generation.py), so a client that disconnects
    partway doesn't stop it: the result is still saved, and a reloaded page
    picks the turn back up from the motion's `generation` field.
    """
    motion = _get_motion(motion_id)
    content = required_str(body(), "content", max_length=20000)
    stage = motion.current_stage
    if not llm.supports_streaming(motion.provider, web_search=stage in llm.WEB_SEARCH_STAGES):
        raise ApiError(
            "This turn cannot be streamed; use the plain endpoint.", 409, code="no_streaming"
        )
    stage, user_message = _begin_turn(motion, content)
    job = generation.start(
        motion, kind="turn", stage=stage, user_message_id=user_message.id, streaming=True
    )
    return _stream_response(_relay(job))


@bp.post("/<uuid:motion_id>/advance/stream")
@login_required
def advance_stage_streaming(motion_id: uuid.UUID):
    """Streaming variant of `advance_stage`."""
    motion = _get_motion(motion_id)
    target = _begin_advance(motion)
    if not llm.supports_streaming(motion.provider, web_search=target in llm.WEB_SEARCH_STAGES):
        raise ApiError(
            "This turn cannot be streamed; use the plain endpoint.", 409, code="no_streaming"
        )
    job = generation.start(
        motion, kind="advance", stage=target, user_message_id=None, streaming=True
    )
    return _stream_response(_relay(job))


@bp.get("/<uuid:motion_id>/export")
@login_required
def export_motion(motion_id: uuid.UUID):
    """Download a stage document as Markdown or PDF.

    Copy-to-clipboard is client-side and needs no endpoint.
    """
    from flask import request

    motion = _get_motion(motion_id)
    fmt = request.args.get("format", "markdown")
    if fmt not in ("markdown", "pdf"):
        raise ApiError("'format' must be 'markdown' or 'pdf'", 422)

    stage = request.args.get("stage", type=int) or motion.current_stage
    if stage not in (1, 2, 3):
        raise ApiError("'stage' must be 1, 2, or 3", 422)

    document = motion.document(stage)
    if not document:
        raise ApiError(f"Stage {stage} has no document to export", 409)

    slug = re.sub(r"[^a-z0-9]+", "-", motion.title.lower()).strip("-") or "motion"
    filename = f"{slug}-stage-{stage}.{'pdf' if fmt == 'pdf' else 'md'}"

    if fmt == "pdf":
        from ..pdf import render_pdf

        body = render_pdf(
            title=motion.title,
            position=motion.position,
            stage=stage,
            markdown_text=document,
        )
        mimetype = "application/pdf"
    else:
        body = document
        mimetype = "text/markdown; charset=utf-8"

    return Response(
        body,
        mimetype=mimetype,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
