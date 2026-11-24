"""Formatted tool system for PhantomBox.

Provides:
1. Tool style formatting (OpenAI, Claude/Anthropic, Gemini classic and flat).
2. Provider style detection (groq, openai, deepseek, mistral, nvidia, z.ai, meta -> openai;
   claude -> anthropic; gemini -> gemini).
3. Tool catalog retrieval and keyword search (search_tools, all_tools).
4. Initial meta tools and common tools setup.
5. Meta tool execution handlers (search_tools, all_tools).
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple, Union

# Common tools that are always available initially alongside meta tools
COMMON_TOOL_NAMES = [
    "create_file",
    "list_dir",
    "create_folder",
    "write_file",
    "delete_file",
    "internet_search",
    "memory",
]

# Meta tool schemas in standard OpenAI format
META_TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "search_tools",
            "description": (
                "Search for relevant tools using keywords. Returns a filtered list of 6-12 most relevant tools. "
                "The available tools in the catalog are the only ones that exist; if a tool cannot be found, "
                "it does not exist. If you cannot find the tool you need, call all_tools for the full catalog."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of search keywords, e.g. ['weather', 'temperature'] or ['git', 'commit']",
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
                "Return the complete catalog of all available tools on the server. "
                "These available tools are the only ones that exist on this server. "
                "If a tool is not present in this catalog, it does not exist."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
]


def detect_provider_style(provider_or_model: str) -> str:
    """Identify the tool style required by the provider.

    Returns one of: 'openai', 'claude', 'gemini'.

    Rules:
    - claude / anthropic -> 'claude'
    - gemini / google -> 'gemini'
    - groq, openai, deepseek, mistral, nvidia, z.ai, meta, openrouter, local, etc. -> 'openai'
    """
    p = (provider_or_model or "").lower().strip()

    if any(k in p for k in ("claude", "anthropic")):
        return "claude"
    if any(k in p for k in ("gemini", "google")):
        return "gemini"
    return "openai"


def _normalize_to_standard_tool(item: Dict[str, Any]) -> Dict[str, Any]:
    """Convert any tool dict into standard OpenAI format {"type": "function", "function": {...}}."""
    if item.get("type") == "function" and isinstance(item.get("function"), dict):
        fn = dict(item["function"])
    elif "name" in item:
        fn = dict(item)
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
    """Format a single tool definition according to provider style.

    - openai:
      {"type": "function", "function": {"name": ..., "description": ..., "parameters": ...}}

    - claude:
      {"name": ..., "description": ..., "input_schema": ...}

    - gemini:
      - flat: {"type": "function", "name": ..., "description": ..., "parameters": ...}
      - declaration: {"name": ..., "description": ..., "parameters": ...}
    """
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
    elif style == "gemini":
        # Gemini parameters clean-up (remove unsupported keywords)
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
    else:  # openai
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
    """Format a list of tools according to the target provider.

    Supports:
    - OpenAI-style: groq, openai, deepseek, mistral, nvidia, z.ai, meta
    - Claude-style: claude (Anthropic)
    - Gemini-style: gemini
    """
    style = detect_provider_style(provider_or_model)

    if style == "gemini" and gemini_wrap_declarations:
        declarations = [format_single_tool(t, style="gemini", gemini_format="declaration") for t in tools]
        return [{"function_declarations": declarations}]

    return [format_single_tool(t, style=style) for t in tools]


def get_full_tool_catalog(include_terminal: bool = True) -> List[Dict[str, Any]]:
    """Return the entire catalog of available tools on the server."""
    from phantombox.tools import get_tool_definitions
    return get_tool_definitions(include_terminal=include_terminal)


def get_initial_tools(
    provider_or_model: str = "openai",
    include_terminal: bool = True,
) -> List[Dict[str, Any]]:
    """Return the initial set of tools: meta tools (search_tools, all_tools) + common tools.

    Common tools:
    - create_file
    - list_dir
    - create_folder
    - write_file
    - delete_file
    - internet_search
    """
    from phantombox.tools import get_tool_definitions

    all_defs = get_tool_definitions(include_terminal=include_terminal)
    defs_by_name = {}
    for d in all_defs:
        std = _normalize_to_standard_tool(d)
        defs_by_name[std["function"]["name"]] = std

    initial_list: List[Dict[str, Any]] = []

    # 1. Meta tools first
    for m in META_TOOL_DEFINITIONS:
        initial_list.append(m)

    # 2. Common tools
    for name in COMMON_TOOL_NAMES:
        if name in defs_by_name:
            initial_list.append(defs_by_name[name])

    style = detect_provider_style(provider_or_model)
    return [format_single_tool(t, style=style) for t in initial_list]


def search_tools_catalog(
    keywords: List[str],
    include_terminal: bool = True,
    min_results: int = 6,
    max_results: int = 12,
) -> Tuple[List[Dict[str, Any]], str]:
    """Filter the full tool catalog using provided keywords.

    Returns: (filtered_tools, explanation_message)
    Prefers returning 6-12 most relevant tools.
    Explains if a tool cannot be found and advises calling all_tools.
    """
    catalog = get_full_tool_catalog(include_terminal=include_terminal)

    if not keywords:
        # Fallback to top tools if no keywords given
        top_slice = catalog[:max_results]
        return top_slice, "No keywords provided. Returning initial tool set. Call all_tools for the complete catalog."

    clean_keywords = [re.escape(k.lower().strip()) for k in keywords if k and k.strip()]
    if not clean_keywords:
        top_slice = catalog[:max_results]
        return top_slice, "No valid keywords provided. Returning initial tool set. Call all_tools for the complete catalog."

    scored_tools: List[Tuple[int, Dict[str, Any]]] = []

    for tool in catalog:
        std = _normalize_to_standard_tool(tool)
        fn = std.get("function", {})
        name = fn.get("name", "").lower()
        desc = fn.get("description", "").lower()
        params = json.dumps(fn.get("parameters", {})).lower()

        score = 0
        for kw in clean_keywords:
            if kw == name:
                score += 15
            elif kw in name:
                score += 8
            if re.search(r"\b" + kw + r"\b", desc):
                score += 5
            elif kw in desc:
                score += 2
            if kw in params:
                score += 1

        if score > 0:
            scored_tools.append((score, std))

    # Sort by descending score
    scored_tools.sort(key=lambda x: x[0], reverse=True)
    matches = [t for _, t in scored_tools]

    if not matches:
        return (
            [],
            (
                f"No tools found matching keywords: {keywords}. "
                "The tools on this server are the only ones available. "
                "If you cannot find the specified tool, call all_tools to view the full catalog."
            ),
        )

    # Return between 6 and 12 tools if possible
    count = min(len(matches), max_results)
    # If we have matches fewer than min_results, return all of them
    selected = matches[:count]

    return (
        selected,
        (
            f"Found {len(selected)} relevant tool(s) for keywords {keywords}. "
            "These tools are the only matching ones on this server. "
            "If the desired tool is not here, it does not exist on this server, "
            "or you may call all_tools for the complete catalog."
        ),
    )


def execute_meta_tool(
    name: str,
    arguments: Dict[str, Any],
    provider_or_model: str = "openai",
    include_terminal: bool = True,
) -> Dict[str, Any]:
    """Execute search_tools or all_tools and format result for model consumption.

    Returns a dict with:
    - tools: formatted tools list in provider's style
    - message: explanatory text
    - count: number of tools returned
    """
    clean_name = (name or "").strip().lower()
    style = detect_provider_style(provider_or_model)

    if clean_name == "all_tools":
        catalog = get_full_tool_catalog(include_terminal=include_terminal)
        formatted = [format_single_tool(t, style=style) for t in catalog]
        return {
            "status": "success",
            "message": (
                f"Full tool catalog ({len(formatted)} tools available). "
                "These available tools are the only ones that exist on this server. "
                "If a tool is not in this list, it does not exist."
            ),
            "count": len(formatted),
            "tools": formatted,
        }

    elif clean_name == "search_tools":
        raw_kw = arguments.get("keywords")
        if isinstance(raw_kw, str):
            keywords = [k.strip() for k in raw_kw.split(",") if k.strip()]
        elif isinstance(raw_kw, list):
            keywords = [str(k).strip() for k in raw_kw if str(k).strip()]
        else:
            keywords = []

        tools_list, msg = search_tools_catalog(keywords, include_terminal=include_terminal)
        formatted = [format_single_tool(t, style=style) for t in tools_list]
        return {
            "status": "success" if formatted else "not_found",
            "message": msg,
            "count": len(formatted),
            "tools": formatted,
        }

    return {
        "status": "error",
        "message": f"Unknown meta tool '{name}'. Valid meta tools are 'search_tools' and 'all_tools'.",
        "count": 0,
        "tools": [],
    }
