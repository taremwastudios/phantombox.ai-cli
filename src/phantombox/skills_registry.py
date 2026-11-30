"""Skill catalog for PhantomBox.

A skill is a directory under ``phantombox/skills`` that contains a
``skill.md`` playbook. The catalog is data-driven: adding a directory is enough
to make the skill searchable, so shipping the next batch never requires code
changes.

The model starts with the small ``search_skill`` / ``load_skill`` meta tools
instead of every playbook in its prompt. Search returns compact metadata; only
a skill the model explicitly loads contributes its full instructions.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SKILLS_DIR = Path(__file__).resolve().parent / "skills"
SKILL_FILENAME = "skill.md"
MAX_SEARCH_RESULTS = 5

_WORD_RE = re.compile(r"[a-z0-9]+")
_TAG_RE = re.compile(r"^\s*tags?\s*:\s*(.+)$", re.IGNORECASE)
_HEADING_RE = re.compile(r"^\s*#\s+(.+?)\s*$")

_CACHE: Optional[List[Dict[str, Any]]] = None


def reload_skills() -> None:
    """Drop the in-memory catalog (used when skills are added at runtime)."""
    global _CACHE
    _CACHE = None


def _words(text: str) -> List[str]:
    return _WORD_RE.findall((text or "").lower())


def _parse_skill(path: Path) -> Optional[Dict[str, Any]]:
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    if not content.strip():
        return None

    title = ""
    tags: List[str] = []
    description = ""
    description_done = False

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        heading = _HEADING_RE.match(line)
        if heading and not title:
            title = heading.group(1).strip()
            continue
        tag_match = _TAG_RE.match(line)
        if tag_match:
            tags = [t.strip() for t in re.split(r"[,;]", tag_match.group(1)) if t.strip()]
            continue
        if line.startswith("#"):
            continue
        if description_done:
            continue
        if line.lower().startswith(("use when", "use this", "when to use")):
            description = line.split(":", 1)[-1].strip()
            description_done = True
            continue
        if not description:
            description = line
            description_done = True

    name = path.parent.name
    if not title:
        title = name.replace("-", " ").replace("_", " ").title()
    if not description:
        description = f"{title} playbook."

    return {
        "name": name,
        "title": title,
        "description": description,
        "tags": tags,
        "path": str(path),
        "content": content,
    }


def list_skills() -> List[Dict[str, Any]]:
    """Return every valid skill, sorted by directory name."""
    global _CACHE
    if _CACHE is not None:
        return _CACHE

    skills: List[Dict[str, Any]] = []
    if SKILLS_DIR.is_dir():
        for child in sorted(SKILLS_DIR.iterdir(), key=lambda p: p.name.lower()):
            if not child.is_dir():
                continue
            skill_file = child / SKILL_FILENAME
            if not skill_file.is_file():
                continue
            parsed = _parse_skill(skill_file)
            if parsed:
                skills.append(parsed)
    _CACHE = skills
    return skills


def _score_skill(skill: Dict[str, Any], keywords: List[str]) -> Tuple[int, int]:
    """Return (total score, name score); name matches outrank text mentions."""
    name = skill["name"].lower()
    name_words = set(_words(name + " " + skill["title"]))
    tags = {t.lower() for t in skill["tags"]}
    title = skill["title"].lower()
    description = skill["description"].lower()
    content = skill["content"].lower()

    name_score = 0
    other_score = 0
    for raw in keywords:
        kw = raw.lower().strip()
        if not kw:
            continue
        kw_words = _words(kw)
        if kw == name:
            name_score += 25
        elif kw in name:
            name_score += 12
        elif all(w in name_words for w in kw_words) and kw_words:
            name_score += 8

        if kw in tags:
            other_score += 10
        elif any(kw in tag or tag in kw for tag in tags):
            other_score += 5
        if kw in title:
            other_score += 6
        if kw in description:
            other_score += 4
        if kw in content:
            other_score += 1
    return name_score * 2 + other_score, name_score


def search_skills(keywords: Any, limit: int = MAX_SEARCH_RESULTS) -> Tuple[List[Dict[str, Any]], str]:
    """Return the closest skill matches and a short instruction message.

    ``keywords`` accepts a list or a comma-separated string. An empty query
    lists the catalog; no match is a normal result, not an error.
    """
    if isinstance(keywords, str):
        clean_keywords = [k.strip() for k in re.split(r"[,;]", keywords) if k.strip()]
    elif isinstance(keywords, (list, tuple, set)):
        clean_keywords = [str(k).strip() for k in keywords if str(k).strip()]
    else:
        clean_keywords = []

    skills = list_skills()
    if not skills:
        return [], (
            "The skill catalog is empty. Continue the task without a skill; "
            "do not search again."
        )

    if not clean_keywords:
        selected = skills[:limit]
        return selected, (
            f"Skill catalog ({len(selected)} of {len(skills)} shown). "
            "Load the one that fits with load_skill(name), or continue without one. "
            "Do not call search_skill again for the same need."
        )

    scored: List[Tuple[int, int, Dict[str, Any]]] = []
    for skill in skills:
        score, name_score = _score_skill(skill, clean_keywords)
        if score > 0:
            scored.append((score, name_score, skill))
    scored.sort(key=lambda item: (-item[0], item[2]["name"]))
    name_matches = [item for item in scored if item[1] > 0]
    pool = name_matches if name_matches else scored
    if pool:
        top_score = pool[0][0]
        cutoff = max(4, int(top_score * 0.35))
        pool = [item for item in pool if item[0] >= cutoff]
    selected = [skill for _score, _name_score, skill in pool[:limit]]

    if not selected:
        return [], (
            f"No skill matches {clean_keywords}. Continue the task without a skill; "
            "do not search again or invent a skill."
        )
    return selected, (
        f"Found {len(selected)} skill(s) for {clean_keywords}. "
        "Call load_skill(name) for the one that fits, then follow its playbook. "
        "If none fits, continue without one."
    )


def _normalize_skill_name(name: str) -> str:
    clean = (name or "").strip().lower()
    clean = clean[:-3] if clean.endswith(".md") else clean
    clean = clean.replace("_", "-").replace(" ", "-")
    return re.sub(r"[^a-z0-9-]", "", clean)


def load_skill(name: str) -> Optional[Dict[str, Any]]:
    """Load one skill by exact name (case/space tolerant)."""
    wanted = _normalize_skill_name(name)
    if not wanted:
        return None
    for skill in list_skills():
        if _normalize_skill_name(skill["name"]) == wanted:
            return skill
        if _normalize_skill_name(skill["title"]) == wanted:
            return skill
    return None


def skill_metadata(skill: Dict[str, Any], include_tags: bool = True) -> Dict[str, Any]:
    """Compact, prompt-friendly view of one skill (content excluded)."""
    data = {
        "name": skill["name"],
        "title": skill["title"],
        "description": skill["description"],
    }
    if include_tags:
        data["tags"] = list(skill.get("tags", []))
    return data
