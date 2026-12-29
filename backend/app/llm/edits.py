"""Applying a chat turn's edits to the stored stage document.

A chat turn never rewrites the document. It returns a list of targeted edits —
"replace this exact passage with that" — and they are applied here, in order,
to the document as stored. Everything the edits don't touch stays byte for byte
as it was, which a full rewrite could never promise: rewritten documents
drifted (seeds reworded, counts changed) even where nothing had been asked for.
"""

from __future__ import annotations

import re

from .base import LLMError


class EditFailed(LLMError):
    """An edit's `find` text could not be placed in the document."""


def _loose(text: str) -> str:
    """A regex matching `text` with any run of whitespace standing for any other."""
    parts = [re.escape(p) for p in text.split()]
    return r"\s+".join(parts)


def _locate(document: str, find: str) -> tuple[int, int]:
    """Where `find` occurs — exactly once — in `document`."""
    count = document.count(find)
    if count == 1:
        start = document.index(find)
        return start, start + len(find)
    if count > 1:
        raise EditFailed(
            "Rhetor's edit matched more than one place in the document, so it "
            "wasn't applied. Nothing was changed — try again, naming the part "
            "you mean more specifically."
        )
    # Models re-type passages with whitespace that differs from the stored
    # text (a wrapped line, a trailing space); allow for that, nothing more.
    matches = list(re.finditer(_loose(find), document)) if find.split() else []
    if len(matches) == 1:
        return matches[0].span()
    raise EditFailed(
        "Rhetor's edit didn't line up with the current document, so it wasn't "
        "applied. Nothing was changed — send your message again."
    )


def apply_edits(document: str, edits: list[dict]) -> str:
    """Apply every edit or none: a half-applied set would leave the document
    in a state nobody asked for."""
    out = document
    for edit in edits:
        find = edit.get("find") or ""
        replace = edit.get("replace") or ""
        if not find.strip():
            # An empty `find` means "append" — the one edit that has no anchor.
            out = out.rstrip("\n") + "\n\n" + replace.strip("\n") + "\n"
            continue
        start, end = _locate(out, find)
        out = out[:start] + replace + out[end:]
    return out
