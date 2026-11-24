"""Per-project rules files.

Every project directory a session works in gets a ``.phantombox/rules.md``
file.  The file is created automatically the first time the directory is
opened and its contents are injected into the model's system prompt on every
request, so instructions written there are always in force for that session's
project without the user having to repeat them in chat.

Keeping the rules on disk (instead of only in the database) means users can
edit them with any editor and commit them alongside the project.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

RULES_DIRNAME = ".phantombox"
RULES_FILENAME = "rules.md"

DEFAULT_RULES = """# PhantomBox session rules

These rules are read automatically on every prompt for this project. Edit this
file to tell the model what it must always (or never) do here.

## How to work
- Read existing files before changing them; do not guess file contents.
- Make the smallest change that solves the task and keep the project's style.
- Run the relevant tests/build after code changes and report the result.
- Do not print whole files in chat when a file tool can write them.

## Project conventions
- Language / framework:
- Formatting / lint command:
- Test command:
- Build command:

## User preferences
- Prefer clear, direct explanations with short examples.
- Ask before destructive actions (deleting files, rewriting history, etc.).
- Use the shared memory tools to remember durable preferences and project facts.

## Do not
- Do not invent commands, files, APIs, or test results.
- Do not expose secrets from environment files or API keys.
"""


def rules_file_path(project_dir: str | Path | None) -> Optional[Path]:
    """Return the rules file path for a project directory (without creating it)."""
    if not project_dir:
        return None
    try:
        base = Path(project_dir).expanduser().resolve()
    except Exception:
        return None
    return base / RULES_DIRNAME / RULES_FILENAME


def ensure_rules_file(project_dir: str | Path | None) -> Optional[Path]:
    """Create ``.phantombox/rules.md`` if missing and return its path.

    Failures are deliberately silent: a read-only project directory must never
    stop a chat session from starting.
    """
    path = rules_file_path(project_dir)
    if path is None:
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(DEFAULT_RULES, encoding="utf-8")
        return path
    except Exception:
        return None


def read_rules(project_dir: str | Path | None, max_chars: int = 12000) -> str:
    """Return the project rules text, creating the file when needed."""
    path = ensure_rules_file(project_dir)
    if path is None or not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return ""
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n\n... (rules truncated)"
    return text
