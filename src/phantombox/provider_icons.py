"""Provider and model icon loader and terminal renderer for PhantomBox.

Uses Pillow to downsample PNGs to colored Unicode half-blocks (▀▄█ ).
Works in ANY terminal (cmd, PowerShell, Windows Terminal, SSH, Kitty, iTerm2, etc.).
No chafa, no ImageMagick, no external deps beyond Pillow.

For true terminal graphics (Kitty/Sixel/iTerm2), use Rich's Image class separately.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

try:
    from PIL import Image
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False

# Background the icons are composited onto (matching chat surface #0d1117).
_ICON_BG = (13, 17, 23, 255)

PROVIDERS_DIR = Path(__file__).parent / "providers"

_ICON_CACHE: dict[str, str] = {}
_PATH_CACHE: dict[str, Optional[Path]] = {}

# Common aliases mapping to provider icon filenames
_ALIASES = {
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
}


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


def find_icon_path(name_or_id: str) -> Optional[Path]:
    """Search for the best-matching PNG icon in the providers directory.

    Prefers dark-mode icons (..._dark.png) as requested, then plain, then color.
    """
    if not name_or_id or not PROVIDERS_DIR.is_dir():
        return None

    clean = name_or_id.lower().strip()
    if clean in _PATH_CACHE:
        return _PATH_CACHE[clean]

    candidates = [clean]
    if "/" in clean:
        parts = clean.split("/")
        candidates.extend(parts)
        candidates.append(parts[0])
        candidates.append(parts[-1])
    if ":" in clean:
        parts = clean.split(":")
        candidates.extend(parts)
        candidates.append(parts[0])
        candidates.append(parts[-1])

    for prefix in ("phantombox/", "server/"):
        if clean.startswith(prefix):
            sub = clean[len(prefix):]
            candidates.append(sub)
            if "/" in sub:
                candidates.extend(sub.split("/"))

    resolved: list[str] = []
    for c in candidates:
        norm = c.strip().lower()
        if norm and norm not in resolved:
            resolved.append(norm)
        if norm in _ALIASES and _ALIASES[norm] not in resolved:
            resolved.append(_ALIASES[norm])

    matched: Optional[Path] = None
    for cand in resolved:
        cand_clean = re.sub(r"[^a-z0-9_]+", "_", cand).strip("_")
        variants = [
            f"{cand_clean}_dark.png",
            f"{cand_clean}.png",
            f"{cand_clean}-color.png",
            f"{cand_clean}_light.png",
            f"{cand}_dark.png",
            f"{cand}.png",
        ]
        for v in variants:
            p = PROVIDERS_DIR / v
            if p.is_file():
                matched = p
                break
        if matched:
            break

    _PATH_CACHE[clean] = matched
    return matched


def _render_icon_blocks(icon_path: Path, width: int) -> str:
    """Render a PNG icon as colored Unicode half-blocks (▀▄█ ).

    Returns Rich-markup text safe for Textual widgets.
    Each column = 1 char wide, 2 half-block rows tall.
    """
    if not _PIL_AVAILABLE:
        return ""

    try:
        im = Image.open(icon_path).convert("RGBA")
        bbox = im.getbbox()
        if bbox:
            im = im.crop(bbox)

        # Composite onto dark background
        bg = Image.new("RGBA", im.size, _ICON_BG)
        im = Image.alpha_composite(bg, im).convert("RGB")

        # Downsample to target width x 2 rows (upper/lower half-blocks)
        # Use a 6x supersample grid for clean edges
        target_w = max(1, int(width))
        target_h = 2  # two half-block rows
        grid_w, grid_h = target_w * 6, target_h * 6
        im = im.resize((grid_w, grid_h), Image.Resampling.LANCZOS)

        def _avg(px: list[tuple[int, int, int]]) -> tuple[int, int, int]:
            if not px:
                return (0, 0, 0)
            n = len(px)
            return (
                sum(p[0] for p in px) // n,
                sum(p[1] for p in px) // n,
                sum(p[2] for p in px) // n,
            )

        cell_h = grid_h // target_h
        cell_w = grid_w // target_w
        parts = []
        for x in range(target_w):
            # Upper half-block row
            top_px = [
                im.getpixel((x * cell_w + dx, 0 * cell_h + dy))
                for dx in range(0, cell_w, 2)
                for dy in range(0, cell_h, 2)
            ]
            # Lower half-block row
            bot_px = [
                im.getpixel((x * cell_w + dx, 1 * cell_h + dy))
                for dx in range(0, cell_w, 2)
                for dy in range(0, cell_h, 2)
            ]

            r1, g1, b1 = _avg(top_px)
            r2, g2, b2 = _avg(bot_px)

            # Luminance check for "empty" (near background)
            def is_dark(r, g, b):
                return (0.299 * r + 0.587 * g + 0.114 * b) < 40

            top_dark = is_dark(r1, g1, b1)
            bot_dark = is_dark(r2, g2, b2)

            if top_dark and bot_dark:
                parts.append(" ")
            elif top_dark:
                # Only lower visible → upper half-block (▄)
                parts.append(f"[#{r2:02x}{g2:02x}{b2:02x}]▄[/]")
            elif bot_dark:
                # Only upper visible → lower half-block (▀)
                parts.append(f"[#{r1:02x}{g1:02x}{b1:02x}]▀[/]")
            else:
                # Both visible → full block with bg color (▀ with bg)
                parts.append(f"[#{r1:02x}{g1:02x}{b1:02x} on #{r2:02x}{g2:02x}{b2:02x}]▀[/]")

        return "".join(parts)

    except Exception:
        return ""


# Provider color mappings - each provider gets a unique gradient of 3 colors
_PROVIDER_COLORS: dict[str, list[str]] = {
    "phantombox": ["#f97316", "#fb923c", "#fdba74"],      # Orange gradient
    "phantomboxai": ["#f97316", "#fb923c", "#fdba74"],    # Orange gradient
    "router": ["#f97316", "#fb923c", "#fdba74"],          # Orange gradient
    "subagents": ["#f97316", "#fb923c", "#fdba74"],       # Orange gradient
    "openai": ["#00a67e", "#10b981", "#34d399"],          # Green gradient
    "chatgpt": ["#00a67e", "#10b981", "#34d399"],         # Green gradient
    "anthropic": ["#d97706", "#f59e0b", "#fbbf24"],       # Amber gradient
    "claude": ["#d97706", "#f59e0b", "#fbbf24"],          # Amber gradient
    "google": ["#1d4ed8", "#3b82f6", "#60a5fa"],          # Blue gradient
    "gemini": ["#1d4ed8", "#3b82f6", "#60a5fa"],          # Blue gradient
    "groq": ["#a21caf", "#d946ef", "#e879f9"],            # Purple/Pink gradient
    "deepseek": ["#0ea5e9", "#38bdf8", "#7dd3fc"],        # Sky blue gradient
    "qwen": ["#7c3aed", "#a855f7", "#c084fc"],            # Violet gradient
    "mistral": ["#e11d48", "#f43f5e", "#fb7185"],         # Red/Pink gradient
    "meta": ["#0369a1", "#0ea5e9", "#38bdf8"],            # Blue gradient
    "llama": ["#0369a1", "#0ea5e9", "#38bdf8"],           # Blue gradient
    "openrouter": ["#0891b2", "#06b6d4", "#22d3ee"],      # Cyan gradient
    "cohere": ["#eab308", "#facc15", "#fde047"],          # Yellow gradient
    "perplexity": ["#2563eb", "#3b82f6", "#60a5fa"],      # Blue gradient
    "xai": ["#3f3f46", "#52525b", "#71717a"],             # Gray gradient
    "grok": ["#3f3f46", "#52525b", "#71717a"],            # Gray gradient
    "local": ["#18181b", "#27272a", "#3f3f46"],           # Dark gray gradient
    "azure": ["#0078d4", "#0099ff", "#4da8ff"],           # Azure blue gradient
    "bedrock": ["#d9440e", "#ff5c00", "#ff8c42"],         # AWS orange gradient
    "huggingface": ["#ffcc00", "#ffdb4d", "#ffe680"],     # Yellow gradient
    "together": ["#18181b", "#27272a", "#3f3f46"],        # Dark gradient
    "together_ai": ["#18181b", "#27272a", "#3f3f46"],     # Dark gradient
    "fireworks": ["#e879f9", "#f0abfc", "#f5d0fe"],       # Pink gradient
    "cerebras": ["#7c3aed", "#a855f7", "#c084fc"],        # Purple gradient
    "minimax": ["#0ea5e9", "#38bdf8", "#7dd3fc"],         # Sky blue gradient
    "moonshot": ["#7c3aed", "#a855f7", "#c084fc"],        # Purple gradient
    "kimi": ["#7c3aed", "#a855f7", "#c084fc"],            # Purple gradient
    "stepfun": ["#10b981", "#34d399", "#6ee7b7"],         # Emerald gradient
    "atlascloud": ["#0891b2", "#06b6d4", "#22d3ee"],      # Cyan gradient
    "assemblyai": ["#f97316", "#fb923c", "#fdba74"],      # Orange gradient
    "akashml": ["#0891b2", "#06b6d4", "#22d3ee"],         # Cyan gradient
    "baseten": ["#7c3aed", "#a855f7", "#c084fc"],         # Purple gradient
    "aionlabs": ["#ec4899", "#f472b6", "#f9a8d4"],        # Pink gradient
    "deepinfra": ["#0ea5e9", "#38bdf8", "#7dd3fc"],       # Sky blue gradient
    "siliconflow": ["#7c3aed", "#a855f7", "#c084fc"],     # Purple gradient
    "nvidia": ["#76b900", "#84cc16", "#a3e637"],          # NVIDIA green gradient
    "zglm": ["#7c3aed", "#a855f7", "#c084fc"],            # Purple gradient
    "qianfan": ["#d97706", "#f59e0b", "#fbbf24"],         # Amber gradient
    "sunbird": ["#f97316", "#fb923c", "#fdba74"],         # Orange gradient
}


def _get_provider_colors(name_or_id: str) -> list[str]:
    """Get the 3-color gradient for a provider."""
    if not name_or_id:
        return ["#6b7280", "#9ca3af", "#d1d5db"]  # Default gray gradient
    
    clean = name_or_id.lower().strip()
    
    # Handle provider/model format (e.g., "openrouter/anthropic/claude-3.5-sonnet")
    # Extract the primary provider
    for prefix in ("phantombox/", "server/", "remote/"):
        if clean.startswith(prefix):
            clean = clean[len(prefix):]
            break
    
    # Try direct match first
    if clean in _PROVIDER_COLORS:
        return _PROVIDER_COLORS[clean]
    
    # Try colon separator
    if ":" in clean:
        prefix = clean.split(":")[0]
        if prefix in _PROVIDER_COLORS:
            return _PROVIDER_COLORS[prefix]
    
    # Try slash separator
    if "/" in clean:
        prefix = clean.split("/")[0]
        if prefix in _PROVIDER_COLORS:
            return _PROVIDER_COLORS[prefix]
    
    # Try aliases
    for alias, canonical in _ALIASES.items():
        if clean == alias and canonical in _PROVIDER_COLORS:
            return _PROVIDER_COLORS[canonical]
        if clean.startswith(alias + "/") and canonical in _PROVIDER_COLORS:
            return _PROVIDER_COLORS[canonical]
    
    # Default gradient based on first character for consistent coloring
    first_char = clean[0] if clean else 'x'
    hue = (ord(first_char) * 137) % 360
    # Convert HSL to hex for Rich markup compatibility
    def hsl_to_hex(h: int, s: int, l: int) -> str:
        s /= 100
        l /= 100
        c = (1 - abs(2 * l - 1)) * s
        x = c * (1 - abs((h / 60) % 2 - 1))
        m = l - c / 2
        if h < 60:
            r, g, b = c, x, 0
        elif h < 120:
            r, g, b = x, c, 0
        elif h < 180:
            r, g, b = 0, c, x
        elif h < 240:
            r, g, b = 0, x, c
        elif h < 300:
            r, g, b = x, 0, c
        else:
            r, g, b = c, 0, x
        r = int((r + m) * 255)
        g = int((g + m) * 255)
        b = int((b + m) * 255)
        return f"#{r:02x}{g:02x}{b:02x}"
    
    return [
        hsl_to_hex(hue, 60, 40),
        hsl_to_hex(hue, 70, 50),
        hsl_to_hex(hue, 80, 65),
    ]


def get_provider_icon_markup(name_or_id: str, width: int = 5) -> str:
    """Generate 3 horizontal colored squares as provider badge.
    
    Returns Rich markup with 3 colored blocks representing the provider's gradient.
    """
    if not name_or_id:
        return ""
    
    clean = name_or_id.lower().strip()
    cache_key = f"{clean}:{width}"
    if cache_key in _ICON_CACHE:
        return _ICON_CACHE[cache_key]
    
    colors = _get_provider_colors(clean)
    
    # Create 3 horizontal squares with the gradient colors
    # Each square is width//3 characters wide
    square_width = max(1, width // 3)
    
    parts = []
    for color in colors:
        parts.append(f"[{color}]{'█' * square_width}[/]")
    
    markup = "".join(parts)
    _ICON_CACHE[cache_key] = markup
    return markup


PROVIDER_EMOJIS: dict[str, str] = {
    "phantombox": "⚡",
    "phantomboxai": "⚡",
    "router": "🔀",
    "subagents": "🤖",
    "openai": "🟢",
    "chatgpt": "🟢",
    "groq": "⚡",
    "anthropic": "🔶",
    "claude": "🔶",
    "google": "🔷",
    "gemini": "🔷",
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
    "together": "🤝",
    "together_ai": "🤝",
    "fireworks": "🎆",
    "cerebras": "🧠",
    "minimax": "🎯",
    "moonshot": "🌙",
    "kimi": "🌙",
    "stepfun": "🪜",
    "atlascloud": "🌐",
    "assemblyai": "🎙️",
    "akashml": "☁️",
    "baseten": "🏗️",
    "aionlabs": "🔬",
}


def get_provider_badge(name_or_id: str, width: int = 4) -> str:
    """Return crisp visual badge for a provider or model.

    Tries half-block ANSI markup from PNG icon first; if unavailable or
    empty, returns clean emoji glyph representation.
    """
    markup = get_provider_icon_markup(name_or_id, width=width)
    if markup and markup.strip():
        return markup

    # Fallback to emoji glyph
    clean = (name_or_id or "").strip().lower()
    for part in [clean] + clean.replace(":", "/").split("/"):
        part = part.strip()
        if part in PROVIDER_EMOJIS:
            return PROVIDER_EMOJIS[part]
        if part in _ALIASES and _ALIASES[part] in PROVIDER_EMOJIS:
            return PROVIDER_EMOJIS[_ALIASES[part]]

    return "●"


# ──────────────────────────────────────────────────────────────────────────────
# Native terminal graphics (Kitty/Sixel/iTerm2) — for full-image display
# ──────────────────────────────────────────────────────────────────────────────

def render_png_native(icon_path: Path, width: int = 20) -> str:
    """Render a PNG using Rich's native terminal graphics protocol.

    Returns ANSI escape sequences for Kitty, iTerm2, Sixel, WezTerm, etc.
    Falls back to half-blocks if terminal doesn't support graphics.

    Usage:
        from rich.console import Console
        console = Console()
        console.print(render_png_native(path))

    Note: This renders DIRECTLY to the terminal, not as markup.
    Cannot be used inside Textual widgets (OptionList, Static, etc.).
    """
    if not _PIL_AVAILABLE:
        return ""

    try:
        from rich.image import Image as RichImage
        from rich.console import Console
        from io import StringIO

        im = Image.open(icon_path).convert("RGBA")
        bbox = im.getbbox()
        if bbox:
            im = im.crop(bbox)

        # Resize to target width, maintain aspect
        aspect = im.height / im.width
        target_h = max(1, int(width * aspect * 0.5))  # half-block correction
        im = im.resize((width, target_h), Image.Resampling.LANCZOS)

        # Composite on dark bg
        bg = Image.new("RGBA", im.size, _ICON_BG)
        im = Image.alpha_composite(bg, im)

        # Save to bytes for Rich
        from io import BytesIO
        buf = BytesIO()
        im.save(buf, format="PNG")
        buf.seek(0)

        rich_img = RichImage.from_bytes(buf.read())
        rich_img._width = width
        rich_img._height = target_h

        # Capture the ANSI output
        console = Console(record=True, force_terminal=True, color_system="truecolor", width=width + 4)
        console.print(rich_img)
        return console.export_text(styles=True).strip()

    except Exception:
        return get_provider_icon_markup(icon_path.stem, width=width // 2) or ""