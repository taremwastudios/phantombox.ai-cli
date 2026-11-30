"""Formatted tool system for PhantomBox.

The model does not receive the whole toolbox on every turn. It starts with a
small control surface:

* ``search_tools`` - return only the tools that match the current need.
* ``all_tools``    - one-shot fallback for the full catalog.
* ``search_skill`` - return matching skill playbooks by keyword.
* ``load_skill``   - read one skill.md playbook.

Discovered tools are ordinary function schemas from here on: the caller adds
them to its active tool list for the next model step (see
``activate_tools_from_result``), so the prompt stays small at the start of the
turn without limiting what the model can eventually do.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any, Dict, List, Optional, Tuple, Union

COMMON_TOOL_NAMES = [
    "list_dir",
    "read_file",
    "create_file",
    "create_folder",
    "write_file",
    "edit_file",
    "delete_file",
    "internet_search",
    "memory",
]

META_TOOL_NAMES = {
    "search_tools",
    "all_tools",
    "search_skill",
    "load_skill",
}

META_TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "search_tools",
            "description": (
                "This is your discovery tool. Call it with capability keywords "
                "(e.g. ['read file'], ['run tests'], ['git diff']) to receive only the "
                "closest matching tools. Matched tools become callable on your next step. "
                "If a search returns nothing, call all_tools once. If the tool is still "
                "absent, it does not exist: tell the user and offer an alternative. "
                "Never repeat the same search."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Capability words, e.g. ['read file'], ['run tests'], ['git', 'commit']",
                    }
                },
                "required": ["keywords"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "all_tools",
            "description": (
                "Fallback only: return every tool available in the current mode and phase. "
                "Call this at most once, and only after search_tools found nothing useful. "
                "If a capability is absent from this catalog, it does not exist."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_skill",
            "description": (
                "Search the skill playbook catalog with keywords. Returns up to five matching "
                "skills with a short description. Call load_skill(name) to read the one that "
                "fits. If nothing matches, continue the task without a skill; do not search again."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Specialty words, e.g. ['debug', 'test failure'] or ['sql', 'migration']",
                    }
                },
                "required": ["keywords"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "load_skill",
            "description": (
                "Read one skill's skill.md playbook by its exact name from search_skill. "
                "Loading a skill adds its workflow and rules to context; follow it for the "
                "current task. Load at most the skills the task actually needs."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Exact skill name, e.g. 'code-debugging'",
                    }
                },
                "required": ["name"],
            },
        },
    },
]

# Natural-language helpers for the keyword matcher. Values are extra search
# terms, not aliases for the returned schema name, so a query like "modify the
# file" finds edit_file and write_file without special-casing the model.
_KEYWORD_EXPANSIONS = {
    "edit": ["write", "replace", "modify", "change"],
    "modify": ["edit", "write", "replace"],
    "change": ["edit", "write"],
    "write": ["edit", "create", "save"],
    "create": ["write", "new"],
    "save": ["write", "create"],
    "read": ["view"],
    "inspect": ["read", "list", "search"],
    "folder": ["directory", "dir", "list"],
    "directory": ["folder", "dir", "list"],
    "shell": ["command", "terminal", "run", "execute"],
    "terminal": ["command", "shell", "run"],
    "execute": ["run", "command", "python", "node"],
    "run": ["execute", "command", "python", "node", "tests"],
    "search": ["grep", "find", "lookup"],
    "web": ["internet", "fetch", "search", "url"],
    "git": ["commit", "branch", "diff", "status", "checkout"],
    "task": ["todo", "plan", "progress"],
    "todo": ["task", "plan", "progress"],
    "test": ["tests", "pytest", "verify"],
    "python": ["run_python", "script"],
    "node": ["run_node", "javascript"],
    "api": ["http", "request", "endpoint"],
}


def detect_provider_style(provider_or_model: str) -> str:
    """Identify the tool style required by the provider.

    Returns one of: 'openai', 'claude', 'gemini'.
    """
    p = (provider_or_model or "").lower().strip()

    if any(k in p for k in ("claude", "anthropic")):
        return "claude"
    if any(k in p for k in ("gemini", "google")):
        return "gemini"
    return "openai"


def _normalize_to_standard_tool(item: Dict[str, Any]) -> Dict[str, Any]:
    """Convert any tool dict into standard OpenAI format."""
    if item.get("type") == "function" and isinstance(item.get("function"), dict):
        fn = copy.deepcopy(item["function"])
    elif "name" in item:
        fn = copy.deepcopy(item)
    else:
        return item

    params = fn.get("parameters") or fn.get("input_schema") or {"type": "object", "properties": {}}
    if not isinstance(params, dict):
        params = {"type": "object", "properties": {}}
    params.setdefault("type", "object")
    params.setdefault("properties", {})

    return {
        "type": "function",
        "function": {
            "name": fn.get("name", ""),
            "description": fn.get("description", ""),
            "parameters": params,
        },
    }


def format_single_tool(tool: Dict[str, Any], style: str = "openai", gemini_format: str = "flat") -> Dict[str, Any]:
    """Format a single tool definition according to provider style."""
    std = _normalize_to_standard_tool(tool)
    fn = std.get("function", {})
    name = fn.get("name", "")
    desc = fn.get("description", "")
    params = dict(fn.get("parameters", {"type": "object", "properties": {}}))

    if style == "claude":
        return {
            "name": name,
            "description": desc,
            "input_schema": params,
        }
    if style == "gemini":
        clean_params = dict(params)
        clean_params.pop("$schema", None)
        props = dict(clean_params.get("properties") or {})
        for k, prop in list(props.items()):
            if isinstance(prop, dict):
                prop_copy = dict(prop)
                prop_copy.pop("default", None)
                props[k] = prop_copy
        clean_params["properties"] = props

        if gemini_format == "declaration":
            return {
                "name": name,
                "description": desc,
                "parameters": clean_params,
            }
        return {
            "type": "function",
            "name": name,
            "description": desc,
            "parameters": clean_params,
        }
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": params,
        },
    }


def format_tools_for_provider(
    tools: List[Dict[str, Any]],
    provider_or_model: str,
    gemini_wrap_declarations: bool = False,
) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    """Format a list of tools according to the target provider."""
    style = detect_provider_style(provider_or_model)

    if style == "gemini" and gemini_wrap_declarations:
        declarations = [format_single_tool(t, style="gemini", gemini_format="declaration") for t in tools]
        return [{"function_declarations": declarations}]

    return [format_single_tool(t, style=style) for t in tools]


def get_full_tool_catalog(include_terminal: bool = True) -> List[Dict[str, Any]]:
    """Return the entire catalog of available work tools on the server."""
    from phantombox.tools import get_tool_definitions

    return [_normalize_to_standard_tool(t) for t in get_tool_definitions(include_terminal=include_terminal)]


def _catalog_by_name(include_terminal: bool = True) -> Dict[str, Dict[str, Any]]:
    return {
        str(tool.get("function", {}).get("name", "")): tool
        for tool in get_full_tool_catalog(include_terminal=include_terminal)
    }


def get_meta_tool_definitions() -> List[Dict[str, Any]]:
    """Standard-format copies of the discovery/control tools."""
    return [json.loads(json.dumps(tool)) for tool in META_TOOL_DEFINITIONS]


def _mode_work_tool_names(mode: Optional[str]) -> Optional[List[str]]:
    if mode is None:
        return None
    from phantombox.modes import mode_tool_names

    return mode_tool_names(mode)


def get_initial_tool_definitions(
    mode: Optional[str] = None,
    include_terminal: bool = True,
    include_common: bool = False,
) -> List[Dict[str, Any]]:
    """The small tool surface sent at the start of a turn.

    * ``mode=None`` (LAN server / remote clients): meta tools, the common tools
      and any requested extras. Kept for clients that expect eager tools.
    * ``mode=<non-build>``: meta tools plus that mode's declared work tools.
    * ``mode='build'``: meta tools plus ``todo``. Everything else is discovered
      on demand, which is the whole point of the small starting prompt.
    * ``mode='ask'``: no tools at all.
    """
    catalog = _catalog_by_name(include_terminal=include_terminal)
    selected: List[Dict[str, Any]] = []
    seen = set()

    def add(tool: Optional[Dict[str, Any]]) -> None:
        if not tool:
            return
        name = str(tool.get("function", {}).get("name", ""))
        if not name or name in seen:
            return
        seen.add(name)
        selected.append(tool)

    if mode is None:
        for meta in get_meta_tool_definitions():
            add(meta)
        for name in COMMON_TOOL_NAMES:
            add(catalog.get(name))
        return selected

    from phantombox.modes import normalize_mode

    clean_mode = normalize_mode(mode)
    work_names = _mode_work_tool_names(clean_mode)

    if work_names == []:
        return []

    if work_names is None:
        for meta in get_meta_tool_definitions():
            add(meta)
        add(catalog.get("todo"))
        return selected

    work_tools = [catalog[name] for name in work_names if name in catalog]
    if not work_tools:
        return []

    # Build is the only mode with a large toolbox, so it is the one that uses
    # discovery. The narrow modes keep their explicit, prompt-stated toolbox.
    for tool in work_tools:
        add(tool)
    if include_common and clean_mode == "debug":
        for name in COMMON_TOOL_NAMES:
            add(catalog.get(name))
    return selected


def get_initial_tools(
    provider_or_model: str = "openai",
    include_terminal: bool = True,
    mode: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Provider-formatted initial tool list (used by the LAN server API)."""
    standard = get_initial_tool_definitions(
        mode=mode,
        include_terminal=include_terminal,
        include_common=(mode is None),
    )
    style = detect_provider_style(provider_or_model)
    return [format_single_tool(t, style=style) for t in standard]


def _expand_keywords(keywords: List[str]) -> List[str]:
    expanded: List[str] = []
    for raw in keywords:
        keyword = str(raw).strip().lower()
        if not keyword:
            continue
        if keyword not in expanded:
            expanded.append(keyword)
        for extra in _KEYWORD_EXPANSIONS.get(keyword, ()):
            extra_lower = extra.lower()
            if extra_lower not in expanded:
                expanded.append(extra_lower)
    return expanded


def _score_tool(tool: Dict[str, Any], keywords: List[str]) -> Tuple[int, int]:
    """Return (total score, name score).

    Name matches always win: if any tool's *name* matches a keyword, the
    description-only matches are dropped. This keeps a search for "read file"
    from returning write/delete tools just because their text mentions files.
    """
    fn = tool.get("function", {})
    name = str(fn.get("name", "")).lower()
    name_words = set(part for part in re.split(r"[^a-z0-9]+", name) if part)
    desc = str(fn.get("description", "")).lower()
    params = json.dumps(fn.get("parameters", {})).lower()

    name_score = 0
    other_score = 0
    for keyword in keywords:
        escaped = re.escape(keyword)
        if keyword == name:
            name_score += 25
        elif keyword in name_words:
            name_score += 10
        elif keyword in name:
            name_score += 4
        if re.search(r"\b" + escaped + r"\b", desc):
            other_score += 5
        elif escaped in desc:
            other_score += 2
        if keyword in params:
            other_score += 1
    return name_score * 2 + other_score, name_score


def _drop_generic_keywords(tools: List[Dict[str, Any]], keywords: List[str]) -> List[str]:
    """Ignore words that match most of the catalog, such as 'file' or 'tool'."""
    if not tools or len(keywords) <= 1:
        return keywords
    threshold = max(4, int(len(tools) * 0.22))
    useful: List[str] = []
    for keyword in keywords:
        matches = 0
        for tool in tools:
            fn = tool.get("function", {})
            haystack = (
                str(fn.get("name", "")).lower()
                + " "
                + str(fn.get("description", "")).lower()
            )
            if keyword in haystack:
                matches += 1
        if matches <= threshold:
            useful.append(keyword)
    return useful or keywords


def search_tools_catalog(
    keywords: List[str],
    include_terminal: bool = True,
    min_results: int = 6,
    max_results: int = 10,
    allowed_names: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    """Return the closest matching work tools and a short instruction message."""
    catalog = get_full_tool_catalog(include_terminal=include_terminal)
    if allowed_names is not None:
        allowed = {str(name) for name in allowed_names}
        catalog = [
            tool for tool in catalog
            if tool.get("function", {}).get("name") in allowed and tool.get("function", {}).get("name") not in META_TOOL_NAMES
        ]

    if not keywords:
        selected = catalog[:max_results]
        return selected, (
            "No keywords provided. Showing the first available tools. "
            "Prefer a targeted search for the capability you need."
        )

    expanded = _expand_keywords(keywords)
    if not expanded:
        selected = catalog[:max_results]
        return selected, (
            "No valid keywords provided. Showing the first available tools. "
            "Prefer a targeted search for the capability you need."
        )
    expanded = _drop_generic_keywords(catalog, expanded)

    scored: List[Tuple[int, int, Dict[str, Any]]] = []
    for tool in catalog:
        score, name_score = _score_tool(tool, expanded)
        if score > 0:
            scored.append((score, name_score, tool))

    scored.sort(key=lambda item: item[0], reverse=True)
    name_matches = [item for item in scored if item[1] > 0]
    pool = name_matches if name_matches else scored
    if pool:
        top_score = pool[0][0]
        cutoff = max(3, int(top_score * 0.35))
        matches = [tool for score, _name_score, tool in pool if score >= cutoff]
    else:
        matches = []
    selected = matches[:max_results]

    if not selected:
        return [], (
            f"No tool matches {keywords}. Call all_tools once for the full catalog available "
            "in this mode/phase. If the capability is still absent, it does not exist here: "
            "explain that and offer an alternative. Do not repeat this search."
        )

    return selected, (
        f"Found {len(selected)} matching tool(s) for {keywords}. These become callable on "
        "your next step. If the exact capability is missing, call all_tools once, then "
        "stop searching and answer."
    )


def _build_meta_response(
    status: str,
    message: str,
    tools: Optional[List[Dict[str, Any]]] = None,
    skills: Optional[List[Dict[str, Any]]] = None,
    provider_or_model: str = "openai",
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    standard_tools = [t for t in (tools or []) if t.get("function", {}).get("name") not in META_TOOL_NAMES]
    style = detect_provider_style(provider_or_model)
    formatted = [format_single_tool(t, style=style) for t in standard_tools]
    names = [str(t.get("function", {}).get("name", "")) for t in standard_tools]
    payload: Dict[str, Any] = {
        "status": status,
        "message": message,
        "count": len(formatted),
        "tool_names": names,
        "tools": formatted,
    }
    if skills is not None:
        payload["skills"] = skills
        payload["skill_count"] = len(skills)
    if extra:
        payload.update(extra)
    return payload


def execute_meta_tool(
    name: str,
    arguments: Dict[str, Any],
    provider_or_model: str = "openai",
    include_terminal: bool = True,
    allowed_names: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Execute one discovery/control meta tool and return a model-readable dict."""
    clean_name = (name or "").strip().lower()

    if clean_name == "all_tools":
        catalog = get_full_tool_catalog(include_terminal=include_terminal)
        if allowed_names is not None:
            allowed = {str(n) for n in allowed_names}
            catalog = [
                tool for tool in catalog
                if tool.get("function", {}).get("name") in allowed
            ]
        return _build_meta_response(
            "success",
            (
                f"Full tool catalog for this mode/phase ({len(catalog)} tools). "
                "If a capability is absent here, it does not exist. Do not call all_tools again."
            ),
            tools=catalog,
            provider_or_model=provider_or_model,
            extra={"tool_names": [str(t.get("function", {}).get("name", "")) for t in catalog]},
        )

    if clean_name == "search_tools":
        raw_kw = arguments.get("keywords")
        if isinstance(raw_kw, str):
            keywords = [k.strip() for k in raw_kw.split(",") if k.strip()]
        elif isinstance(raw_kw, (list, tuple)):
            keywords = [str(k).strip() for k in raw_kw if str(k).strip()]
        else:
            keywords = []

        tools_list, message = search_tools_catalog(
            keywords,
            include_terminal=include_terminal,
            allowed_names=allowed_names,
        )
        return _build_meta_response(
            "success" if tools_list else "not_found",
            message,
            tools=tools_list,
            provider_or_model=provider_or_model,
        )

    if clean_name == "search_skill":
        from phantombox.skills_registry import search_skills, skill_metadata

        raw_kw = arguments.get("keywords")
        if isinstance(raw_kw, str):
            keywords = [k.strip() for k in re.split(r"[,;]", raw_kw) if k.strip()]
        elif isinstance(raw_kw, (list, tuple)):
            keywords = [str(k).strip() for k in raw_kw if str(k).strip()]
        else:
            keywords = []

        skills, message = search_skills(keywords)
        payload = _build_meta_response(
            "success" if skills else "not_found",
            message,
            tools=[],
            skills=[skill_metadata(skill) for skill in skills],
            provider_or_model=provider_or_model,
        )
        if skills:
            payload["load_instruction"] = "Call load_skill(name) with the exact name of the skill that fits."
        return payload

    if clean_name == "load_skill":
        from phantombox.skills_registry import load_skill

        name_arg = str(arguments.get("name") or arguments.get("skill") or "").strip()
        skill = load_skill(name_arg)
        if not skill:
            return _build_meta_response(
                "not_found",
                (
                    f"No skill named '{name_arg}'. Continue the task without a skill. "
                    "Do not keep searching for a skill."
                ),
                tools=[],
                skills=[],
                provider_or_model=provider_or_model,
            )
        return {
            "status": "success",
            "message": (
                f"Loaded skill '{skill['name']}'. Follow its workflow and rules for this task. "
                "It is guidance, not a new tool."
            ),
            "skill": skill["name"],
            "title": skill["title"],
            "content": skill["content"],
            "count": 0,
            "tool_names": [],
            "tools": [],
        }

    return _build_meta_response(
        "error",
        f"Unknown meta tool '{name}'. Valid meta tools are search_tools, all_tools, search_skill and load_skill.",
        tools=[],
        provider_or_model=provider_or_model,
    )


def tool_names_from_result(result: Any) -> List[str]:
    """Extract newly discoverable tool names from a meta tool result."""
    data = result
    if isinstance(result, str):
        try:
            data = json.loads(result)
        except Exception:
            return []
    if not isinstance(data, dict):
        return []
    names = data.get("tool_names")
    if not isinstance(names, list):
        return []
    return [str(name) for name in names if str(name)]


def activate_tools_from_result(
    active_tools: List[Dict[str, Any]],
    result: Any,
    include_terminal: bool = True,
    allowed_names: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Add tools named by a meta result to an active standard-format tool list."""
    if not isinstance(active_tools, list):
        return active_tools
    names = tool_names_from_result(result)
    if not names:
        return list(active_tools)

    catalog = _catalog_by_name(include_terminal=include_terminal)
    allowed = {str(name) for name in allowed_names} if allowed_names is not None else None

    active = [_normalize_to_standard_tool(tool) for tool in active_tools]
    existing = {
        str(tool.get("function", {}).get("name", ""))
        for tool in active
    }
    for name in names:
        if name in existing or name in META_TOOL_NAMES:
            continue
        if allowed is not None and name not in allowed:
            continue
        tool = catalog.get(name)
        if not tool:
            continue
        active.append(tool)
        existing.add(name)
    return active
