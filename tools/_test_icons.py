import sys
from pathlib import Path
from PIL import Image

PROVIDERS_DIR = Path("src/phantombox/providers")

_ICON_CACHE = {}

def get_provider_icon_markup(name_or_pid: str, width: int = 2) -> str:
    """Generate compact 2x1 ANSI half-block markup for a provider/model icon."""
    if not name_or_pid:
        return ""
    
    clean = name_or_pid.lower().strip()
    if clean in _ICON_CACHE:
        return _ICON_CACHE[clean]

    # Map common aliases/variations
    aliases = {
        "anthropic": "claude",
        "google": "gemini",
        "google-genai": "gemini",
        "xai": "grok",
        "local": "phantomboxai",
        "phantombox": "phantomboxai",
        "llama": "meta",
        "llama.cpp": "phantomboxai",
        "meta-llama": "meta",
    }
    
    # Candidate base names
    candidates = [clean]
    if "/" in clean:
        parts = clean.split("/")
        candidates.extend(parts)
        candidates.append(parts[-1])
    if ":" in clean:
        parts = clean.split(":")
        candidates.extend(parts)
        candidates.append(parts[-1])
        
    resolved_candidates = []
    for c in candidates:
        resolved_candidates.append(c)
        if c in aliases:
            resolved_candidates.append(aliases[c])
            
    # Search for matching icon file
    matched_path = None
    for cand in resolved_candidates:
        cand_clean = cand.replace("-", "_").replace(" ", "_")
        # Try dark icon first
        p_dark = PROVIDERS_DIR / f"{cand_clean}_dark.png"
        if p_dark.is_file():
            matched_path = p_dark
            break
        p_plain = PROVIDERS_DIR / f"{cand_clean}.png"
        if p_plain.is_file():
            matched_path = p_plain
            break
        p_color = PROVIDERS_DIR / f"{cand_clean}-color.png"
        if p_color.is_file():
            matched_path = p_color
            break
        # Also try with hyphens
        p_hyphen_dark = PROVIDERS_DIR / f"{cand}_dark.png"
        if p_hyphen_dark.is_file():
            matched_path = p_hyphen_dark
            break
        p_hyphen = PROVIDERS_DIR / f"{cand}.png"
        if p_hyphen.is_file():
            matched_path = p_hyphen
            break

    if not matched_path:
        _ICON_CACHE[clean] = ""
        return ""

    try:
        im = Image.open(matched_path).convert("RGBA")
        # Height is 2 pixels for a 1-character line of half-blocks (top + bottom)
        h = 2
        w = width
        im = im.resize((w, h), Image.Resampling.LANCZOS)
        
        parts = []
        for x in range(w):
            r1, g1, b1, a1 = im.getpixel((x, 0))
            r2, g2, b2, a2 = im.getpixel((x, 1))
            
            # Threshold alpha for transparency against dark terminal
            if a1 < 40 and a2 < 40:
                parts.append(" ")
            elif a1 < 40:
                parts.append(f"[#{r2:02x}{g2:02x}{b2:02x}]▄[/]")
            elif a2 < 40:
                parts.append(f"[#{r1:02x}{g1:02x}{b1:02x}]▀[/]")
            else:
                parts.append(f"[#{r1:02x}{g1:02x}{b1:02x} on #{r2:02x}{g2:02x}{b2:02x}]▀[/]")
                
        markup = "".join(parts)
        _ICON_CACHE[clean] = markup
        return markup
    except Exception:
        _ICON_CACHE[clean] = ""
        return ""

# Test several keys
test_keys = [
    "openai", "groq", "anthropic", "claude", "gemini", "deepseek",
    "meta", "mistral", "qwen", "local", "groq/openai/gpt-oss-120b", "phantombox/router"
]
for k in test_keys:
    m = get_provider_icon_markup(k, width=2)
    print(f"{k:25} -> {bool(m)} (len {len(m)})")
