"""Provider and model icon loader - simple colored squares for each provider.

No external dependencies, no graphics protocols, no PNG files needed.
Just clean, consistent colored squares that work in ANY terminal.
"""

from __future__ import annotations

from typing import Optional


# ──────────────────────────────────────────────────────────────────────────────
# Provider Color Palette - each provider gets a distinct, recognizable color
# ──────────────────────────────────────────────────────────────────────────────

# Format: "provider_id": ("display_name", "hex_color")
# Colors chosen for good visibility on dark backgrounds (#0d1117)
_PROVIDER_PALETTE: dict[str, tuple[str, str]] = {
    # Core / Router
    "phantombox": ("PhantomBox", "#f97316"),       # Orange
    "phantomboxai": ("PhantomBox", "#f97316"),
    "router": ("Router", "#f97316"),
    "subagents": ("Subagents", "#f97316"),

    # Major Cloud Providers
    "openai": ("OpenAI", "#00a67e"),               # Dark green
    "chatgpt": ("ChatGPT", "#00a67e"),
    "anthropic": ("Anthropic", "#d97706"),         # Amber
    "claude": ("Claude", "#d97706"),
    "google": ("Google", "#1d4ed8"),               # Blue
    "gemini": ("Gemini", "#1d4ed8"),
    "google-genai": ("Gemini", "#1d4ed8"),

    # Inference Providers
    "groq": ("Groq", "#f97316"),                   # Orange
    "deepseek": ("DeepSeek", "#0ea5e9"),           # Sky blue
    "qwen": ("Qwen", "#7c3aed"),                   # Violet
    "mistral": ("Mistral", "#e11d48"),             # Red/Pink (orange-red)
    "meta": ("Meta", "#0369a1"),                   # Blue
    "llama": ("Llama", "#0369a1"),
    "openrouter": ("OpenRouter", "#10b981"),       # Light green (emerald)
    "cohere": ("Cohere", "#eab308"),               # Yellow
    "perplexity": ("Perplexity", "#2563eb"),       # Blue
    "xai": ("xAI", "#3f3f46"),                     # Dark gray
    "grok": ("Grok", "#3f3f46"),

    # Local / Self-hosted
    "local": ("Local", "#18181b"),                 # Very dark
    "llama.cpp": ("Local", "#18181b"),

    # Enterprise Cloud
    "azure": ("Azure AI", "#0078d4"),              # Azure blue
    "azureai": ("Azure AI", "#0078d4"),
    "bedrock": ("Bedrock", "#d9440e"),             # AWS Orange
    "vertex": ("Vertex AI", "#1d4ed8"),
    "vertexai": ("Vertex AI", "#1d4ed8"),

    # Other Providers
    "huggingface": ("Hugging Face", "#ffcc00"),    # Yellow
    "hf": ("Hugging Face", "#ffcc00"),
    "together": ("Together AI", "#18181b"),
    "together_ai": ("Together AI", "#18181b"),
    "fireworks": ("Fireworks AI", "#e879f9"),      # Pink
    "fireworks_ai": ("Fireworks AI", "#e879f9"),
    "cerebras": ("Cerebras", "#7c3aed"),           # Purple
    "minimax": ("MiniMax", "#0ea5e9"),             # Sky blue
    "moonshot": ("Moonshot", "#7c3aed"),           # Purple
    "kimi": ("Kimi", "#7c3aed"),
    "stepfun": ("StepFun", "#10b981"),             # Emerald
    "atlascloud": ("AtlasCloud", "#0891b2"),       # Cyan
    "assemblyai": ("AssemblyAI", "#f97316"),       # Orange
    "akashml": ("Akash", "#0891b2"),
    "baseten": ("BaseTen", "#7c3aed"),
    "aionlabs": ("Aion Labs", "#ec4899"),          # Pink
    "deepinfra": ("DeepInfra", "#0ea5e9"),
    "siliconflow": ("SiliconFlow", "#7c3aed"),
    "nvidia": ("NVIDIA", "#0f5132"),               # Dark green (NVIDIA green)
    "zglm": ("Z.ai", "#7c3aed"),
    "qianfan": ("Qianfan", "#d97706"),
    "sunbird": ("Sunbird", "#f97316"),
    "opassum": ("Opassum", "#6366f1"),
    "fikracode": ("Fikra Code", "#22c55e"),

    # Additional
    "copilot": ("Copilot", "#00a67e"),
    "replicate": ("Replicate", "#e11d48"),
    "palmyra": ("Palmyra", "#d97706"),
    "nova": ("Nova", "#1d4ed8"),
    "sakana": ("Sakana", "#7c3aed"),
    "stability": ("Stability AI", "#0ea5e9"),
    "together": ("Together", "#18181b"),
    "tenacent": ("Tencent", "#e11d48"),
    "bytedance": ("ByteDance", "#1d4ed8"),
    "alibaba": ("Alibaba", "#e11d48"),
    "doubao": ("Doubao", "#e11d48"),
    "kwaipilot": ("KwaiPilot", "#7c3aed"),
    "liquid": ("Liquid AI", "#0ea5e9"),
    "ling": ("Ling", "#7c3aed"),
    "longcat": ("Longcat", "#0ea5e9"),
    "midjourney": ("Midjourney", "#ec4899"),
    "morph": ("Morph", "#7c3aed"),
    "nousresearch": ("Nous Research", "#d97706"),
    "perceptron": ("Perceptron", "#2563eb"),
    "relace": ("Relace", "#0ea5e9"),
    "reka": ("Reka", "#7c3aed"),
    "reflection": ("Reflection", "#0ea5e9"),
    "suno": ("Suno", "#ec4899"),
    "typesafeai": ("TypeSafe AI", "#7c3aed"),
    "inference": ("Inference.net", "#0ea5e9"),
    "inception": ("Inception", "#d97706"),
    "ibm": ("IBM", "#0062ff"),
    "ai2": ("AI2", "#0062ff"),
    "ai21": ("AI21 Labs", "#d97706"),
    "adobe": ("Adobe", "#ff0000"),
    "phantomboxai": ("PhantomBox", "#f97316"),
}


# Aliases for common alternative names
_PROVIDER_ALIASES: dict[str, str] = {
    "anthropic": "claude",
    "google": "gemini",
    "google-genai": "gemini",
    "xai": "grok",
    "local": "phantomboxai",
    "phantombox": "phantomboxai",
    "llama": "meta",
    "llama.cpp": "phantomboxai",
    "meta-llama": "meta",
    "router": "route",
    "phantombox/router": "phantomboxai",
    "phantombox/subagents": "phantomboxai",
    "hf": "huggingface",
    "together": "together_ai",
    "fireworks": "fireworks_ai",
    "chatgpt": "openai",
    "vertex": "vertexai",
}


def _normalize_provider_id(name_or_id: str) -> str:
    """Normalize a provider/model identifier to a canonical provider ID."""
    if not name_or_id:
        return ""
    
    clean = name_or_id.lower().strip()
    
    # Handle provider/model format - extract primary provider
    for prefix in ("phantombox/", "server/", "remote/"):
        if clean.startswith(prefix):
            clean = clean[len(prefix):]
            break
    
    # Split by common separators and take first part
    for sep in (":", "/"):
        if sep in clean:
            clean = clean.split(sep)[0]
            break
    
    # Apply aliases
    if clean in _PROVIDER_ALIASES:
        clean = _PROVIDER_ALIASES[clean]
    
    return clean


def get_model_short_name(model_id: str) -> str:
    """Return only the model name (e.g. 'gpt-oss-120b' from 'groq/openai/gpt-oss-120b')."""
    if not model_id:
        return ""
    clean = model_id.strip()
    if "/" in clean:
        parts = clean.split("/")
        return parts[-1]
    if ":" in clean:
        parts = clean.split(":")
        return parts[-1]
    return clean


def get_model_provider_name(model_id: str) -> str:
    """Return the primary provider name from a full model identifier."""
    if not model_id:
        return ""
    clean = model_id.strip()
    if "/" in clean:
        parts = clean.split("/")
        return parts[0]
    if ":" in clean:
        parts = clean.split(":")
        return parts[0]
    return clean


def get_provider_color(name_or_id: str) -> str:
    """Get the hex color for a provider."""
    provider_id = _normalize_provider_id(name_or_id)
    if provider_id in _PROVIDER_PALETTE:
        return _PROVIDER_PALETTE[provider_id][1]
    # Default: muted gray for unknown providers
    return "#6b7280"


def get_provider_display_name(name_or_id: str) -> str:
    """Get the display name for a provider."""
    provider_id = _normalize_provider_id(name_or_id)
    if provider_id in _PROVIDER_PALETTE:
        return _PROVIDER_PALETTE[provider_id][0]
    return provider_id.capitalize() if provider_id else "Unknown"


def get_provider_badge(name_or_id: str, width: int = 1) -> str:
    """Return a small colored square badge for a provider.

    Returns Rich markup with a small colored block.
    Example: "[#00a67e]■[/]" for OpenAI (dark green)
    """
    if not name_or_id:
        return ""
    
    color = get_provider_color(name_or_id)
    # Use small square (■) instead of full block (█) for compact display
    square = "■" * max(1, width)
    return f"[{color}]{square}[/]"


def get_provider_icon_markup(name_or_id: str, width: int = 1) -> str:
    """Generate provider badge markup (alias for get_provider_badge)."""
    return get_provider_badge(name_or_id, width)


def get_provider_badge_with_name(name_or_id: str, width: int = 1) -> str:
    """Return a small colored square with provider name.
    
    Example: "[#00a67e]■[/] OpenAI"
    """
    if not name_or_id:
        return ""
    
    color = get_provider_color(name_or_id)
    name = get_provider_display_name(name_or_id)
    # Use small square (■) for compact display
    square = "■" * max(1, width)
    return f"[{color}]{square}[/] {name}"


def get_provider_emoji(name_or_id: str) -> str:
    """Get a simple emoji fallback for providers without color support."""
    provider_id = _normalize_provider_id(name_or_id)
    
    emoji_map = {
        "phantombox": "⚡",
        "router": "🔀",
        "subagents": "🤖",
        "openai": "🟢",
        "anthropic": "🔶",
        "claude": "🔶",
        "google": "🔷",
        "gemini": "🔷",
        "groq": "⚡",
        "deepseek": "🐋",
        "meta": "♾️",
        "llama": "🦙",
        "mistral": "🌪️",
        "qwen": "🟣",
        "openrouter": "🌐",
        "cohere": "🔘",
        "perplexity": "🔍",
        "xai": "✖️",
        "grok": "✖️",
        "local": "💻",
        "azure": "☁️",
        "bedrock": "📦",
        "huggingface": "🤗",
        "together_ai": "🤝",
        "fireworks_ai": "🎆",
        "cerebras": "🧠",
        "minimax": "🎯",
        "moonshot": "🌙",
        "kimi": "🌙",
        "stepfun": "🪜",
        "nvidia": "🟢",
    }
    
    return emoji_map.get(provider_id, "●")


def list_known_providers() -> list[tuple[str, str, str]]:
    """Return list of (provider_id, display_name, hex_color) for all known providers."""
    return [(pid, name, color) for pid, (name, color) in _PROVIDER_PALETTE.items()]