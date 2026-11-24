"""Provider and model icon loader and terminal half-block renderer."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional

from PIL import Image
from rich.text import Text

_ICON_CACHE: Dict[str, Text] = {}

PROVIDER_ALIASES: Dict[str, str] = {
    "openai": "openai",
    "anthropic": "claude",
    "claude": "claude",
    "google": "gemini",
    "gemini": "gemini",
    "deepseek": "deepseek",
    "groq": "groq",
    "mistral": "mistral",
    "qwen": "qwen",
    "alibaba": "qwen",
    "meta": "meta",
    "llama": "meta",
    "cerebras": "cerebras",
    "perplexity": "perplexity",
    "openrouter": "openrouter",
    "huggingface": "huggingface",
    "hf": "huggingface",
    "together": "together_ai",
    "together_ai": "together_ai",
    "fireworks": "fireworks_ai",
    "fireworks_ai": "fireworks_ai",
    "cohere": "cohere",
    "minimax": "minimax",
    "azure": "azureai",
    "azureai": "azureai",
    "bedrock": "bedrock",
    "vertex": "vertexai",
    "vertexai": "vertexai",
    "copilot": "copilot",
    "grok": "grok",
    "xai": "grok",
    "moonshot": "moonshot",
    "kimi": "kimi",
    "stepfun": "stepfun",
    "siliconflow": "qwen",
    "phantombox": "phantomboxai",
    "router": "route",
    "subagents": "phantomboxai",
}


def _candidate_dirs() -> list[Path]:
    dirs = [
        Path(__file__).parent / "providers",
        Path.cwd() / "providers",
        Path.cwd() / "src" / "phantombox" / "providers",
        Path(__file__).parent.parent.parent / "images_web",
        Path.cwd() / "images_web",
    ]
    return [d for d in dirs if d.exists() and d.is_dir()]


def find_provider_icon_path(identifier: str) -> Optional[Path]:
    """Find the best icon file for a provider or model name.
    
    Prefers white/dark icons (*_dark.png) for dark terminal themes, then standard .png.
    """
    clean = (identifier or "").strip().lower().replace("\\", "/")
    if not clean:
        return None

    # Handle paths like groq/openai/gpt-oss-120b or openai:gpt-4o
    parts = clean.replace(":", "/").split("/")
    candidates = []
    # 1. Primary provider
    if parts:
        p0 = parts[0]
        mapped = PROVIDER_ALIASES.get(p0, p0)
        candidates.append(mapped)
        if mapped != p0:
            candidates.append(p0)
    # 2. Secondary provider if multi-level (e.g. groq/openai)
    if len(parts) > 1:
        p1 = parts[1]
        mapped1 = PROVIDER_ALIASES.get(p1, p1)
        candidates.append(mapped1)
    # 3. Model family cues (e.g. llama, deepseek, qwen, gpt, claude)
    full_str = clean
    for cue, target in (
        ("gpt", "openai"),
        ("claude", "claude"),
        ("gemini", "gemini"),
        ("deepseek", "deepseek"),
        ("qwen", "qwen"),
        ("llama", "meta"),
        ("mistral", "mistral"),
        ("grok", "grok"),
        ("router", "route"),
        ("subagent", "phantomboxai"),
    ):
        if cue in full_str and target not in candidates:
            candidates.append(target)

    search_dirs = _candidate_dirs()

    # Priority suffixes: _dark.png first (preferred white icons), then .png, -color.png, _light.png
    suffix_order = ["_dark.png", ".png", "-color.png", "_light.png"]

    for name in candidates:
        for suffix in suffix_order:
            fname = f"{name}{suffix}"
            for d in search_dirs:
                p = d / fname
                if p.is_file():
                    return p

    return None


def get_icon_rich_text(
    identifier: str,
    width: int = 2,
    height: int = 1,
    bg_hex: str = "#0d1117",
) -> Text:
    """Render a provider icon into a Rich Text half-block snippet (e.g. 2 cols x 1 row)."""
    cache_key = f"{identifier}:{width}:{height}:{bg_hex}"
    if cache_key in _ICON_CACHE:
        return _ICON_CACHE[cache_key].copy()

    icon_path = find_provider_icon_path(identifier)
    if not icon_path:
        # Default fallback for local or unrecognized: empty
        res = Text("")
        _ICON_CACHE[cache_key] = res
        return res.copy()

    try:
        # Parse background hex
        bg_hex_clean = bg_hex.lstrip("#")
        def_bg_r = int(bg_hex_clean[0:2], 16) if len(bg_hex_clean) >= 6 else 13
        def_bg_g = int(bg_hex_clean[2:4], 16) if len(bg_hex_clean) >= 6 else 17
        def_bg_b = int(bg_hex_clean[4:6], 16) if len(bg_hex_clean) >= 6 else 23

        img = Image.open(icon_path).convert("RGBA")
        img = img.resize((width, height * 2), Image.Resampling.LANCZOS)

        t = Text()
        for x in range(width):
            r1, g1, b1, a1 = img.getpixel((x, 0))
            r2, g2, b2, a2 = img.getpixel((x, 1))

            fg_r = int(r1 * (a1 / 255.0) + def_bg_r * (1.0 - a1 / 255.0))
            fg_g = int(g1 * (a1 / 255.0) + def_bg_g * (1.0 - a1 / 255.0))
            fg_b = int(b1 * (a1 / 255.0) + def_bg_b * (1.0 - a1 / 255.0))

            bot_r = int(r2 * (a2 / 255.0) + def_bg_r * (1.0 - a2 / 255.0))
            bot_g = int(g2 * (a2 / 255.0) + def_bg_g * (1.0 - a2 / 255.0))
            bot_b = int(b2 * (a2 / 255.0) + def_bg_b * (1.0 - a2 / 255.0))

            t.append("\u2580", style=f"rgb({fg_r},{fg_g},{fg_b}) on rgb({bot_r},{bot_g},{bot_b})")

        _ICON_CACHE[cache_key] = t
        return t.copy()
    except Exception:
        fallback = Text("")
        _ICON_CACHE[cache_key] = fallback
        return fallback.copy()


def get_short_model_name(model_identifier: str) -> str:
    """Extract bare model name without provider prefix.
    
    e.g. 'groq/openai/gpt-oss-120b' -> 'gpt-oss-120b'
         'openai/gpt-4o' -> 'gpt-4o'
         'anthropic:claude-3-5-sonnet' -> 'claude-3-5-sonnet'
         'qwen2.5-0.5b' -> 'qwen2.5-0.5b'
    """
    clean = (model_identifier or "").strip()
    if not clean or clean == "(no model selected)":
        return clean

    if clean.startswith("phantombox/"):
        return clean

    parts = clean.replace(":", "/").split("/")
    return parts[-1] if parts else clean
