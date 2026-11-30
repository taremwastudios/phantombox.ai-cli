"""Task-list state for Plan & Build turns.

The model owns the list: it rewrites the whole list at the start of each phase
and after each completed step. This module is the shared store so the tool, the
phase orchestrator and the prompt-footer progress indicator all read the same
state. State is keyed by a caller-provided scope (the chat session id), so two
open sessions cannot overwrite each other.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Dict, Iterable, List

MAX_ITEMS = 50
MAX_TEXT_CHARS = 240

VALID_STATUSES = ("pending", "in_progress", "done")
_STATUS_ALIASES = {
    "pending": "pending",
    "todo": "pending",
    "open": "pending",
    "queued": "pending",
    "not_started": "pending",
    "not-started": "pending",
    "in_progress": "in_progress",
    "in-progress": "in_progress",
    "inprogress": "in_progress",
    "doing": "in_progress",
    "active": "in_progress",
    "current": "in_progress",
    "started": "in_progress",
    "wip": "in_progress",
    "done": "done",
    "complete": "done",
    "completed": "done",
    "finished": "done",
    "closed": "done",
}

_STORE: Dict[str, Dict[str, Any]] = {}
_LOCK = threading.Lock()
_CHECKBOX_RE = re.compile(r"^\s*(?:[-*+]\s*)?(?:\[( |x|X)\]\s*)?")


def _scope_key(scope: str) -> str:
    return (scope or "default").strip() or "default"


def _normalize_status(value: Any) -> str:
    raw = str(value or "pending").strip().lower()
    return _STATUS_ALIASES.get(raw, "pending")


def _clean_text(value: Any) -> str:
    text = str(value or "").strip()
    match = _CHECKBOX_RE.match(text)
    if match and match.group(0):
        text = text[match.end():].strip()
    text = " ".join(text.split())
    return text[:MAX_TEXT_CHARS]


def _normalize_items(items: Any) -> List[Dict[str, str]]:
    if isinstance(items, str):
        raw_items: Iterable[Any] = items.splitlines()
    elif isinstance(items, (list, tuple)):
        raw_items = items
    else:
        raw_items = []

    cleaned: List[Dict[str, str]] = []
    for raw in raw_items:
        if isinstance(raw, dict):
            text = _clean_text(
                raw.get("text")
                or raw.get("task")
                or raw.get("title")
                or raw.get("content")
                or ""
            )
            status = _normalize_status(raw.get("status"))
        else:
            text = _clean_text(raw)
            status = "done" if re.match(r"^\s*(?:[-*+]\s*)?\[[xX]\]", str(raw or "")) else "pending"
        if not text:
            continue
        cleaned.append({"text": text, "status": status})
        if len(cleaned) >= MAX_ITEMS:
            break
    return cleaned


def progress_circle(done: int, total: int) -> str:
    """Small progress glyph for the prompt footer."""
    if total <= 0:
        return "○"
    ratio = done / total
    if ratio >= 1:
        return "●"
    if ratio >= 0.75:
        return "◕"
    if ratio >= 0.5:
        return "◑"
    if ratio > 0:
        return "◔"
    return "○"


def _state_from(items: List[Dict[str, str]], phase: str) -> Dict[str, Any]:
    total = len(items)
    done = sum(1 for item in items if item["status"] == "done")
    in_progress = sum(1 for item in items if item["status"] == "in_progress")
    pending = total - done - in_progress
    return {
        "phase": phase or "",
        "total": total,
        "done": done,
        "pending": pending,
        "in_progress": in_progress,
        "progress": f"{done}/{total}",
        "circle": progress_circle(done, total),
        "items": [dict(item) for item in items],
    }


def set_phase(scope: str, phase: str) -> Dict[str, Any]:
    key = _scope_key(scope)
    with _LOCK:
        entry = _STORE.setdefault(key, {"items": [], "phase": ""})
        entry["phase"] = (phase or "").strip().lower()
        return _state_from(entry["items"], entry["phase"])


def replace_todos(scope: str, items: Any, phase: str = "") -> Dict[str, Any]:
    key = _scope_key(scope)
    normalized = _normalize_items(items)
    with _LOCK:
        entry = _STORE.setdefault(key, {"items": [], "phase": ""})
        entry["items"] = normalized
        if phase:
            entry["phase"] = phase.strip().lower()
        return _state_from(entry["items"], entry["phase"])


def hydrate_todos(scope: str, items: Any, phase: str = "") -> Dict[str, Any]:
    """Restore a saved list without treating it as a model rewrite."""
    key = _scope_key(scope)
    normalized = _normalize_items(items)
    with _LOCK:
        _STORE[key] = {
            "items": normalized,
            "phase": (phase or "").strip().lower(),
        }
        entry = _STORE[key]
        return _state_from(entry["items"], entry["phase"])


def get_state(scope: str) -> Dict[str, Any]:
    key = _scope_key(scope)
    with _LOCK:
        entry = _STORE.get(key, {"items": [], "phase": ""})
        return _state_from(entry["items"], entry["phase"])


def get_items(scope: str) -> List[Dict[str, str]]:
    return get_state(scope)["items"]


def clear_todos(scope: str, keep_phase: bool = False) -> Dict[str, Any]:
    key = _scope_key(scope)
    with _LOCK:
        entry = _STORE.setdefault(key, {"items": [], "phase": ""})
        entry["items"] = []
        if not keep_phase:
            entry["phase"] = ""
        return _state_from(entry["items"], entry["phase"])


def summary_text(state: Dict[str, Any]) -> str:
    """Readable rendering used inside the tool result."""
    phase = state.get("phase") or "build"
    lines = [
        f"Task list ({phase}): {state['done']}/{state['total']} done"
    ]
    if not state["items"]:
        lines.append("(empty - rewrite the list for this phase)")
        return "\n".join(lines)
    icons = {"done": "●", "in_progress": "◐", "pending": "○"}
    for index, item in enumerate(state["items"], 1):
        lines.append(f"{icons.get(item['status'], '○')} {index}. {item['text']} [{item['status']}]")
    return "\n".join(lines)
