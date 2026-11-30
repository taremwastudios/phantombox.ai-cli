"""Tool execution lifecycle status helper for SSE streaming."""

from typing import Any, Dict


def format_tool_status_message(tool_name: str, arguments: Dict[str, Any]) -> str:
    """Format human-friendly real-time status message for tool execution."""
    clean_name = (tool_name or "").strip().lower()

    if clean_name in ("search_tools", "all_tools"):
        return "Searching tools"

    if clean_name == "search_skill":
        return "Searching skills"

    if clean_name == "load_skill":
        skill = arguments.get("name") or "skill"
        return f"Loaded skill {skill}"

    if clean_name == "todo":
        action = str(arguments.get("action") or "list").lower()
        if action == "write":
            items = arguments.get("items") or []
            return f"Updated task list ({len(items)} items)" if isinstance(items, list) else "Updated task list"
        if action == "clear":
            return "Cleared task list"
        return "Read task list"

    if clean_name == "create_file":
        path = arguments.get("path") or "file"
        return f"Created file {path}"

    if clean_name == "write_file":
        path = arguments.get("path") or "file"
        return f"Wrote file {path}"

    if clean_name == "edit_file":
        path = arguments.get("path") or "file"
        return f"Edited file {path}"

    if clean_name == "read_file":
        path = arguments.get("path") or "file"
        return f"Read file {path}"

    if clean_name == "list_dir":
        path = arguments.get("path") or "workspace"
        return f"Listing {path}"

    if clean_name == "create_folder":
        path = arguments.get("path") or "folder"
        return f"Created folder {path}"

    if clean_name == "delete_file":
        path = arguments.get("path") or "file"
        return f"Deleted {path}"

    if clean_name == "move_file":
        src = arguments.get("source_path") or ""
        dst = arguments.get("destination_path") or ""
        return f"Moved {src} to {dst}" if src and dst else "Moved file"

    if clean_name == "internet_search":
        q = arguments.get("query") or ""
        return f"Searched online for '{q}'" if q else "Searched online"

    if clean_name == "get_weather":
        loc = arguments.get("location") or ""
        return f"Retrieved weather for {loc}" if loc else "Retrieved weather"

    if clean_name in ("run_command", "execute_command"):
        cmd = arguments.get("command") or ""
        return f"Executed command: {cmd[:30]}..." if len(cmd) > 30 else f"Executed command: {cmd}"

    if clean_name.startswith("git_"):
        sub = clean_name[4:]
        return f"Executed git {sub}"

    return f"Executed {tool_name}"
