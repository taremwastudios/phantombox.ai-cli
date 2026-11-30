"""Configuration storage for phantombox."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from phantombox.env import get_data_dir

CONFIG_FILE = get_data_dir() / "config.json"

# Settings that belong to a chat session, not to the whole application.
# When a session is active these are stored on the session row and merged over
# the global defaults, so two sessions can use different permission modes,
# search/thinking toggles and path scopes at the same time.
SESSION_SCOPED_KEYS = {
    "permission_mode",
    "allowed_read_paths",
    "allowed_write_paths",
    "custom_auto_approve_tools",
    "enable_internet_search",
    "enable_thinking",
    "mode",
}

_ACTIVE_SESSION_ID: str | None = None


def set_active_session(session_id: str | None) -> None:
    """Tell the config layer which chat session is currently active."""
    global _ACTIVE_SESSION_ID
    _ACTIVE_SESSION_ID = session_id or None


def get_active_session() -> str | None:
    return _ACTIVE_SESSION_ID


def _session_overrides() -> Dict[str, Any]:
    if not _ACTIVE_SESSION_ID:
        return {}
    try:
        from phantombox.sessions import get_session_settings

        data = get_session_settings(_ACTIVE_SESSION_ID)
    except Exception:
        return {}
    return {k: v for k, v in data.items() if k in SESSION_SCOPED_KEYS}

DEFAULT_CONFIG: Dict[str, Any] = {
    "user_name": "User",
    "assistant_name": "Assistant",
    "theme_color": "#f97316",
    "user_color": "#58a6ff",
    "assistant_color": "#f97316",
    # Tool permissions & scope
    # permission_mode: 'restricted' | 'custom' | 'full_access'
    "permission_mode": "restricted",
    # Path scopes within phantombox-dir: ['*'] means all files and folders in phantombox-dir
    # Or specific subfolder(s) e.g. ['projects', 'notes']
    "allowed_read_paths": ["*"],
    "allowed_write_paths": ["*"],
    # For 'custom' mode: which tools can run without confirmation
    # Tools in auto_approve_tools run without asking; others ask for confirmation
    "custom_auto_approve_tools": ["list_dir", "read_file", "create_file", "create_folder", "internet_search"],
    # Online internet search capability toggle
    "enable_internet_search": True,
    # Model thinking / internal deep reasoning directive toggle
    "enable_thinking": False,
    # Task mode (chat | learn | ask | debug | review | build). Each mode gates
    # which models may be selected; see phantombox.modes.
    "mode": "build",
    # External cloud LLM providers: provider_id -> {"api_key": "...", "enabled": True}
    "providers": {},
    # PhantomBox Server configuration
    "server": {
        "host": "0.0.0.0",
        "port": 8443,
        "discoverable": True,
        "users": {},
        "remote_servers": {},
    },
    # Subagents configuration
    "subagents": {
        "agents": {},  # nickname -> {"nickname": str, "model": str, "role": str, "system_prompt": str, "scripts": [...]}
        "global_auto": False,  # Automatically assign a subagent when chat starts
        "global_auto_nickname": "",
    },
    # PhantomBox Smart Router configuration
    "router": {
        "enabled": True,
        "max_exploratory_attempts": 10,  # Max random attempts before falling back to known healthy model
        "timeout_per_attempt": 6.0,      # Seconds timeout per provider probe
        "strategy": "adaptive",          # 'adaptive' | 'fastest' | 'random'
        "successful_models": [],         # List of {"model_id": "...", "provider": "...", "last_latency": 1.2, "success_count": 5}
    },
}


def load_config() -> Dict[str, Any]:
    """Load configuration, merging session overrides over the global defaults."""
    if not CONFIG_FILE.exists():
        merged = dict(DEFAULT_CONFIG)
    else:
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
            merged = dict(DEFAULT_CONFIG)
            merged.update(data)
        except Exception:
            merged = dict(DEFAULT_CONFIG)
    merged.update(_session_overrides())
    return merged


def save_config(config: Dict[str, Any]) -> None:
    """Save persistent global configuration to disk."""
    try:
        CONFIG_FILE.write_text(json.dumps(config, indent=2), encoding="utf-8")
    except Exception:
        pass


def get_config_val(key: str, default: Any = None) -> Any:
    cfg = load_config()
    return cfg.get(key, default)


def set_config_val(key: str, value: Any, scope: str = "auto") -> None:
    """Persist a config value.

    Session-scoped keys (permissions, search/thinking toggles, path scopes) are
    written to the active session when one is set, so changing them in
    ``/settings`` never leaks into other chats. Everything else stays global.
    Pass ``scope="global"`` to force a global write.
    """
    if scope != "global" and key in SESSION_SCOPED_KEYS and _ACTIVE_SESSION_ID:
        try:
            from phantombox.sessions import get_session_settings, save_session_settings

            current = get_session_settings(_ACTIVE_SESSION_ID)
            current[key] = value
            if save_session_settings(_ACTIVE_SESSION_ID, current):
                return
        except Exception:
            pass
    cfg = load_config()
    cfg[key] = value
    save_config(cfg)


def reset_config_val(key: str, scope: str = "auto") -> Any:
    """Reset a key to its default value and return the new value.

    For session-scoped keys this clears the per-session override so the
    session immediately falls back to the global value again.
    """
    if scope != "global" and key in SESSION_SCOPED_KEYS and _ACTIVE_SESSION_ID:
        try:
            from phantombox.sessions import get_session_settings, save_session_settings

            current = get_session_settings(_ACTIVE_SESSION_ID)
            if key in current:
                current.pop(key, None)
                save_session_settings(_ACTIVE_SESSION_ID, current)
            return get_config_val(key, DEFAULT_CONFIG.get(key))
        except Exception:
            pass
    cfg = load_config()
    default_val = DEFAULT_CONFIG.get(key)
    cfg[key] = default_val
    save_config(cfg)
    return default_val
