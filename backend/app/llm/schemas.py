"""The structured-output contract every chat turn requests.

webapp-design.md § Structured Output Contract: each call returns the chat
`reply` plus either the whole stage `document` (the first turn, and opening a
stage) or, on an ordinary chat turn, a list of targeted `edits` to it. The first
turn of a motion additionally names the motion, position, and sidebar title.
"""

from __future__ import annotations

from ..models import POSITIONS

_REPLY = {
    "type": "string",
    "description": "The conversational message shown in the chat panel. Do not "
    "repeat the document here.",
}

_DOCUMENT = {
    "type": "string",
    "description": "The complete Markdown document for the current stage. This "
    "replaces the previous document wholesale, so it must always be the full "
    "text, never a diff or excerpt.",
}

# A chat turn never rewrites the document: it returns targeted edits, applied
# server-side to the stored text (`llm/edits.py`). Returning the full document
# every turn made each message slow, and the rewrite drifted — seeds reworded,
# counts changed — even where nothing had been asked for. `edits` stays
# required (an empty list means "no change") so strict-mode providers accept it.
_EDITS = {
    "type": "array",
    "description": "Targeted edits to the current document, applied in order. "
    "Empty list if the message asks for no change (an acknowledgement, a "
    "question, discussion). Never rewrite or re-type parts the user did not ask "
    "to change.",
    "items": {
        "type": "object",
        "properties": {
            "find": {
                "type": "string",
                "description": "An exact passage copied from the current "
                "document — usually one line, a seed, a field or a paragraph — "
                "long enough to occur only once. Empty string to append at the end.",
            },
            "replace": {
                "type": "string",
                "description": "What replaces it. Empty string deletes it.",
            },
        },
        "required": ["find", "replace"],
        "additionalProperties": False,
    },
}

TURN_SCHEMA: dict = {
    "type": "object",
    "properties": {"reply": _REPLY, "edits": _EDITS},
    "required": ["reply", "edits"],
    "additionalProperties": False,
}

#: Opening a stage — or a chat turn on a stage with no document yet — writes
#: the whole document.
ADVANCE_SCHEMA: dict = {
    "type": "object",
    "properties": {"reply": _REPLY, "document": _DOCUMENT},
    "required": ["reply", "document"],
    "additionalProperties": False,
}

FIRST_TURN_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "reply": _REPLY,
        "document": _DOCUMENT,
        # Left to itself the model renames the same motion differently every
        # run ("THW ban zoos", "Banning zoos as OG", "Banning Zoos Opening
        # Government"), which makes the sidebar unreadable across sessions.
        # The format is therefore fully determined by the motion and position.
        "title": {
            "type": "string",
            "description": (
                "The sidebar title, in exactly this format: "
                "'<PREFIX> <Core> (<POSITION>)'. "
                "PREFIX is the motion's own abbreviation in capitals — THW, "
                "THBT, THS, THO, THP, THR, THR — or omitted entirely if the "
                "motion does not start with one. "
                "Core is the motion's proposition in Title Case with articles "
                "lowercased, built ONLY from the motion's own nouns and verbs "
                "with no paraphrasing: 'This House Would ban zoos' becomes 'Ban "
                "Zoos'. POSITION is OG, OO, CG or CO. "
                "Examples: 'THW Ban Zoos (OG)', 'THBT Social Media Has Harmed "
                "Democracy (CO)'. "
                "The title names the debate topic and nothing else. It must "
                "NEVER contain words describing the work or the current stage — "
                "no 'seed', 'seeds', 'bench', 'shortlist', 'pool', 'scoring', "
                "'ranking', 'ideas', 'case', 'draft'. The title is fixed for the "
                "life of the motion, so a word that only makes sense in Stage 1 "
                "does not belong in it. "
                "For a long motion, keep only the part that distinguishes it "
                "and drop subordinate clauses, qualifiers and examples — "
                "'THO the FDA's decision to fast track the approval of "
                "Glucagon-like Peptide-1 drugs' becomes 'THO Fast-Tracking "
                "GLP-1 Approval (OO)'. Never exceed 60 characters including "
                "the position; if it still would, cut at a word boundary and "
                "end with a single ellipsis character before the position."
            ),
        },
        "motionText": {
            "type": "string",
            "description": "The motion exactly as the user stated it, e.g. "
            "'This House Would ban private schools'.",
        },
        "position": {
            "type": "string",
            # "" is allowed on purpose. With only the four positions in the
            # enum, a user who gave a motion but no position forced the model
            # to pick one — it guessed OG, the guess was saved, and every later
            # turn presented it as settled.
            "enum": [*POSITIONS, ""],
            "description": "The BP position the user is preparing, exactly as "
            "they stated it. Empty string if they have not clearly named one of "
            "OG, OO, CG or CO — never a guess or a default.",
        },
    },
    "required": ["reply", "document", "title", "motionText", "position"],
    "additionalProperties": False,
}
