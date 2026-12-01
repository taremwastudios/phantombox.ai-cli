"""Model management for phantombox."""

from __future__ import annotations

import signal
import sys
import threading
import time
from pathlib import Path

import httpx
from rich.console import Console
from rich.progress import (
    Progress,
    BarColumn,
    DownloadColumn,
    TransferSpeedColumn,
    TimeRemainingColumn,
    TextColumn,
)
from rich.table import Table

from phantombox.env import get_models_dir

console = Console()

# ----------------------------------------------------------------------
# Curated models, grouped by provider family
# ----------------------------------------------------------------------

# Providers are shown first (`phantombox models`), then their models can be
# listed with `phantombox models <provider>`. Every entry is a verified GGUF
# quant hosted on Hugging Face; `url` is the direct resolve/... link so the
# downloader never has to guess a filename.
MODEL_CATALOG: dict[str, dict[str, dict]] = {
    "qwen": {
        "name": "Qwen (Alibaba)",
        "description": "Qwen2.5 / Qwen3 instruct family — strong generalists at every size",
        "models": {
            "qwen2.5-0.5b": {
                "name": "Qwen2.5-0.5B-Instruct",
                "size": "≈ 400 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf",
                "description": "Very small & fast – good for testing",
                "filename": "qwen2.5-0.5b-instruct-q4_k_m.gguf",
            },
            "qwen2.5-1.5b": {
                "name": "Qwen2.5-1.5B-Instruct",
                "size": "≈ 1.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf",
                "description": "Small but surprisingly capable",
                "filename": "qwen2.5-1.5b-instruct-q4_k_m.gguf",
            },
            "qwen2.5-3b": {
                "name": "Qwen2.5-3B-Instruct",
                "size": "≈ 1.9 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf",
                "description": "Balanced small generalist",
                "filename": "qwen2.5-3b-instruct-q4_k_m.gguf",
            },
            "qwen2.5-7b": {
                "name": "Qwen2.5-7B-Instruct",
                "size": "≈ 4.7 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen2.5-7B-Instruct-GGUF/resolve/main/qwen2.5-7b-instruct-q4_k_m.gguf",
                "description": "All-round 7B workhorse",
                "filename": "qwen2.5-7b-instruct-q4_k_m.gguf",
            },
            "qwen2.5-14b": {
                "name": "Qwen2.5-14B-Instruct",
                "size": "≈ 9.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen2.5-14B-Instruct-GGUF/resolve/main/qwen2.5-14b-instruct-q4_k_m.gguf",
                "description": "Strong mid-size reasoning",
                "filename": "qwen2.5-14b-instruct-q4_k_m.gguf",
            },
            "qwen2.5-32b": {
                "name": "Qwen2.5-32B-Instruct",
                "size": "≈ 20 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen2.5-32B-Instruct-GGUF/resolve/main/qwen2.5-32b-instruct-q4_k_m.gguf",
                "description": "High-capability generalist",
                "filename": "qwen2.5-32b-instruct-q4_k_m.gguf",
            },
            "qwen2.5-coder-1.5b": {
                "name": "Qwen2.5-Coder-1.5B-Instruct",
                "size": "≈ 1.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct-GGUF/resolve/main/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
                "description": "Tiny code model",
                "filename": "qwen2.5-coder-1.5b-instruct-q4_k_m.gguf",
            },
            "qwen2.5-coder-7b": {
                "name": "Qwen2.5-Coder-7B-Instruct",
                "size": "≈ 4.7 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-7B-Instruct-GGUF/resolve/main/qwen2.5-coder-7b-instruct-q4_k_m.gguf",
                "description": "Solid everyday coding model",
                "filename": "qwen2.5-coder-7b-instruct-q4_k_m.gguf",
            },
            "qwen2.5-coder-14b": {
                "name": "Qwen2.5-Coder-14B-Instruct",
                "size": "≈ 9.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-14B-Instruct-GGUF/resolve/main/qwen2.5-coder-14b-instruct-q4_k_m.gguf",
                "description": "Strong mid-size coder",
                "filename": "qwen2.5-coder-14b-instruct-q4_k_m.gguf",
            },
            "qwen2.5-coder-32b": {
                "name": "Qwen2.5-Coder-32B-Instruct",
                "size": "≈ 20 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen2.5-Coder-32B-Instruct-GGUF/resolve/main/qwen2.5-coder-32b-instruct-q4_k_m.gguf",
                "description": "Top-tier open coding model",
                "filename": "qwen2.5-coder-32b-instruct-q4_k_m.gguf",
            },
            "qwen3-0.6b": {
                "name": "Qwen3-0.6B",
                "size": "≈ 500 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/resolve/main/Qwen3-0.6B-Q4_K_M.gguf",
                "description": "Smallest Qwen3, hybrid thinking mode",
                "filename": "Qwen3-0.6B-Q4_K_M.gguf",
            },
            "qwen3-1.7b": {
                "name": "Qwen3-1.7B",
                "size": "≈ 1.1 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/resolve/main/Qwen3-1.7B-Q4_K_M.gguf",
                "description": "Compact Qwen3 with reasoning toggle",
                "filename": "Qwen3-1.7B-Q4_K_M.gguf",
            },
            "qwen3-4b": {
                "name": "Qwen3-4B",
                "size": "≈ 2.5 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/main/Qwen3-4B-Q4_K_M.gguf",
                "description": "Efficient Qwen3 with thinking mode",
                "filename": "Qwen3-4B-Q4_K_M.gguf",
            },
            "qwen3-8b": {
                "name": "Qwen3-8B",
                "size": "≈ 5.2 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen3-8B-GGUF/resolve/main/Qwen3-8B-Q4_K_M.gguf",
                "description": "Strong Qwen3 generalist",
                "filename": "Qwen3-8B-Q4_K_M.gguf",
            },
            "qwen3-14b": {
                "name": "Qwen3-14B",
                "size": "≈ 9.3 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen3-14B-GGUF/resolve/main/Qwen3-14B-Q4_K_M.gguf",
                "description": "High-capability Qwen3",
                "filename": "Qwen3-14B-Q4_K_M.gguf",
            },
            "qwen3-30b-a3b": {
                "name": "Qwen3-30B-A3B",
                "size": "≈ 18 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen3-30B-A3B-GGUF/resolve/main/Qwen3-30B-A3B-Q4_K_M.gguf",
                "description": "MoE: 30B total, ~3B active — fast quality",
                "filename": "Qwen3-30B-A3B-Q4_K_M.gguf",
            },
            "qwen3-coder-30b-a3b": {
                "name": "Qwen3-Coder-30B-A3B-Instruct",
                "size": "≈ 18 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen3-Coder-30B-A3B-Instruct-GGUF/resolve/main/Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf",
                "description": "MoE coder: 30B total, ~3B active",
                "filename": "Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf",
            },
            "qwen3-4b-instruct-2507": {
                "name": "Qwen3-4B-Instruct-2507",
                "size": "≈ 2.5 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
                "description": "2025 refresh of Qwen3 4B",
                "filename": "Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
            },
            "qwen3-30b-a3b-instruct-2507": {
                "name": "Qwen3-30B-A3B-Instruct-2507",
                "size": "≈ 18 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF/resolve/main/Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf",
                "description": "2025 refresh of the 30B-A3B MoE",
                "filename": "Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf",
            },
            "qwen2-vl-2b": {
                "name": "Qwen2-VL-2B-Instruct",
                "size": "≈ 1.6 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Qwen2-VL-2B-Instruct-GGUF/resolve/main/Qwen2-VL-2B-Instruct-Q4_K_M.gguf",
                "description": "Qwen vision-language 2B",
                "filename": "Qwen2-VL-2B-Instruct-Q4_K_M.gguf",
            },
            "qwen2-vl-7b": {
                "name": "Qwen2-VL-7B-Instruct",
                "size": "≈ 5.2 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Qwen2-VL-7B-Instruct-GGUF/resolve/main/Qwen2-VL-7B-Instruct-Q4_K_M.gguf",
                "description": "Qwen vision-language 7B",
                "filename": "Qwen2-VL-7B-Instruct-Q4_K_M.gguf",
            },
            "qwen3-guard-0.6b": {
                "name": "Qwen3Guard-0.6B",
                "size": "≈ 500 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Qwen/Qwen3Guard-0.6B-GGUF/resolve/main/Qwen3Guard-0.6B-Q4_K_M.gguf",
                "description": "Qwen safety classification guard",
                "filename": "Qwen3Guard-0.6B-Q4_K_M.gguf",
            },
        },
    },
    "llama": {
        "name": "Llama (Meta)",
        "description": "Meta's Llama 3.2 / 3.1 instruct models",
        "models": {
            "llama3.2-1b": {
                "name": "Llama-3.2-1B-Instruct",
                "size": "≈ 800 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Llama-3.2-1B-Instruct-GGUF/resolve/main/Llama-3.2-1B-Instruct-Q4_K_M.gguf",
                "description": "Meta's small instruction model",
                "filename": "Llama-3.2-1B-Instruct-Q4_K_M.gguf",
            },
            "llama3.2-3b": {
                "name": "Llama-3.2-3B-Instruct",
                "size": "≈ 2.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf",
                "description": "Efficient everyday assistant",
                "filename": "Llama-3.2-3B-Instruct-Q4_K_M.gguf",
            },
            "llama3.1-8b": {
                "name": "Llama-3.1-8B-Instruct",
                "size": "≈ 4.9 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf",
                "description": "Popular all-purpose 8B",
                "filename": "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf",
            },
            "llama3.1-70b": {
                "name": "Llama-3.1-70B-Instruct",
                "size": "≈ 42 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Meta-Llama-3.1-70B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-70B-Instruct-Q4_K_M.gguf",
                "description": "Flagship Llama 3.1 for high-end hardware",
                "filename": "Meta-Llama-3.1-70B-Instruct-Q4_K_M.gguf",
            },
            "llama3.3-70b": {
                "name": "Llama-3.3-70B-Instruct",
                "size": "≈ 42 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Llama-3.3-70B-Instruct-GGUF/resolve/main/Llama-3.3-70B-Instruct-Q4_K_M.gguf",
                "description": "Latest Llama 70B, improved instruction following",
                "filename": "Llama-3.3-70B-Instruct-Q4_K_M.gguf",
            },
            "llama2-7b": {
                "name": "Llama-2-7B-Chat",
                "size": "≈ 3.9 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/TheBloke/Llama-2-7B-Chat-GGUF/resolve/main/llama-2-7b-chat.Q4_K_M.gguf",
                "description": "The classic Llama 2 chat model",
                "filename": "llama-2-7b-chat.Q4_K_M.gguf",
            },
            "llama2-13b": {
                "name": "Llama-2-13B-Chat",
                "size": "≈ 7.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/TheBloke/Llama-2-13B-chat-GGUF/resolve/main/llama-2-13b-chat.Q4_K_M.gguf",
                "description": "Larger classic Llama 2",
                "filename": "llama-2-13b-chat.Q4_K_M.gguf",
            },
            "codellama-7b": {
                "name": "CodeLlama-7B-Instruct",
                "size": "≈ 3.9 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/TheBloke/CodeLlama-7B-Instruct-GGUF/resolve/main/codellama-7b-instruct.Q4_K_M.gguf",
                "description": "Meta's original code model",
                "filename": "codellama-7b-instruct.Q4_K_M.gguf",
            },
            "codellama-13b": {
                "name": "CodeLlama-13B-Instruct",
                "size": "≈ 7.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/TheBloke/CodeLlama-13B-Instruct-GGUF/resolve/main/codellama-13b-instruct.Q4_K_M.gguf",
                "description": "Larger original CodeLlama",
                "filename": "codellama-13b-instruct.Q4_K_M.gguf",
            },
        },
    },
    "gemma": {
        "name": "Gemma (Google)",
        "description": "Google's open Gemma 2 / 3 instruct models",
        "models": {
            "gemma2-2b": {
                "name": "Gemma-2-2b-it",
                "size": "≈ 1.7 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/google/gemma-2-2b-it-GGUF/resolve/main/gemma-2-2b-it-q4_k_m.gguf",
                "description": "Tiny Google instruction model",
                "filename": "gemma-2-2b-it-q4_k_m.gguf",
            },
            "gemma2-9b": {
                "name": "Gemma-2-9b-it",
                "size": "≈ 5.4 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/google/gemma-2-9b-it-GGUF/resolve/main/gemma-2-9b-it-q4_k_m.gguf",
                "description": "Strong Google 9B generalist",
                "filename": "gemma-2-9b-it-q4_k_m.gguf",
            },
            "gemma3-1b": {
                "name": "Gemma-3-1b-it",
                "size": "≈ 800 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/google/gemma-3-1b-it-GGUF/resolve/main/gemma-3-1b-it-Q4_K_M.gguf",
                "description": "Smallest Gemma 3, 128k context",
                "filename": "gemma-3-1b-it-Q4_K_M.gguf",
            },
            "gemma3-4b": {
                "name": "Gemma-3-4b-it",
                "size": "≈ 2.6 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/google/gemma-3-4b-it-GGUF/resolve/main/gemma-3-4b-it-Q4_K_M.gguf",
                "description": "Efficient Gemma 3 with vision",
                "filename": "gemma-3-4b-it-Q4_K_M.gguf",
            },
            "gemma3-12b": {
                "name": "Gemma-3-12b-it",
                "size": "≈ 7.3 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/google/gemma-3-12b-it-GGUF/resolve/main/gemma-3-12b-it-Q4_K_M.gguf",
                "description": "Mid-size multimodal Gemma 3",
                "filename": "gemma-3-12b-it-Q4_K_M.gguf",
            },
            "gemma3-27b": {
                "name": "Gemma-3-27b-it",
                "size": "≈ 16 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/google/gemma-3-27b-it-GGUF/resolve/main/gemma-3-27b-it-Q4_K_M.gguf",
                "description": "Flagship Gemma 3 generalist",
                "filename": "gemma-3-27b-it-Q4_K_M.gguf",
            },
            "codegemma-2b": {
                "name": "CodeGemma-2b",
                "size": "≈ 1.7 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/codegemma-2b-GGUF/resolve/main/codegemma-2b-Q4_K_M.gguf",
                "description": "Google small code completion model",
                "filename": "codegemma-2b-Q4_K_M.gguf",
            },
            "codegemma-7b": {
                "name": "CodeGemma-7b-it",
                "size": "≈ 5.4 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/codegemma-7b-it-GGUF/resolve/main/codegemma-7b-it-Q4_K_M.gguf",
                "description": "Google instruction-tuned code model",
                "filename": "codegemma-7b-it-Q4_K_M.gguf",
            },
            "shieldgemma-2b": {
                "name": "ShieldGemma-2b-it",
                "size": "≈ 1.7 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/shieldgemma-2b-it-GGUF/resolve/main/shieldgemma-2b-it-Q4_K_M.gguf",
                "description": "Google safety policy classifier",
                "filename": "shieldgemma-2b-it-Q4_K_M.gguf",
            },
        },
    },
    "phi": {
        "name": "Phi (Microsoft)",
        "description": "Microsoft's small-but-mighty Phi instruct models",
        "models": {
            "phi3.5-mini": {
                "name": "Phi-3.5-mini-instruct",
                "size": "≈ 2.2 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Phi-3.5-mini-instruct-GGUF/resolve/main/Phi-3.5-mini-instruct-Q4_K_M.gguf",
                "description": "Strong small model from Microsoft",
                "filename": "Phi-3.5-mini-instruct-Q4_K_M.gguf",
            },
            "phi4-mini": {
                "name": "Phi-4-mini-instruct",
                "size": "≈ 2.5 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/unsloth/phi-4-mini-GGUF/resolve/main/phi-4-mini-Q4_K_M.gguf",
                "description": "Latest compact Phi generation",
                "filename": "phi-4-mini-Q4_K_M.gguf",
            },
            "phi4": {
                "name": "Phi-4 (14B)",
                "size": "≈ 9.1 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/microsoft/phi-4-gguf/resolve/main/phi-4-q4_k_m.gguf",
                "description": "Microsoft 14B reasoning-capable model",
                "filename": "phi-4-q4_k_m.gguf",
            },
            "phi4-reasoning-plus": {
                "name": "Phi-4-Reasoning-Plus (14B)",
                "size": "≈ 9.1 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/unsloth/phi-4-reasoning-plus-GGUF/resolve/main/phi-4-reasoning-plus-Q4_K_M.gguf",
                "description": "Microsoft's chain-of-thought Phi",
                "filename": "phi-4-reasoning-plus-Q4_K_M.gguf",
            },
            "phi2": {
                "name": "Phi-2 (2.7B)",
                "size": "≈ 1.8 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/TheBloke/phi-2-GGUF/resolve/main/phi-2.Q4_K_M.gguf",
                "description": "The original tiny Phi",
                "filename": "phi-2.Q4_K_M.gguf",
            },
            "phi3-mini-3.8b": {
                "name": "Phi-3-mini-3.8B-instruct",
                "size": "≈ 2.4 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/microsoft/Phi-3-mini-4k-instruct-gguf/resolve/main/Phi-3-mini-4k-instruct-q4.gguf",
                "description": "Phi-3 mini on 4k context",
                "filename": "Phi-3-mini-4k-instruct-q4.gguf",
            },
            "phi3-medium-14b": {
                "name": "Phi-3-medium-14B-instruct",
                "size": "≈ 8.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/microsoft/Phi-3-medium-128k-instruct-gguf/resolve/main/Phi-3-medium-128k-instruct-q4.gguf",
                "description": "Phi-3 medium with 128k context",
                "filename": "Phi-3-medium-128k-instruct-q4.gguf",
            },
        },
    },
    "mistral": {
        "name": "Mistral",
        "description": "Mistral / Ministral open-weight models",
        "models": {
            "mistral-7b": {
                "name": "Mistral-7B-Instruct-v0.3",
                "size": "≈ 4.4 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/mistralai/Mistral-7B-Instruct-v0.3-GGUF/resolve/main/Mistral-7B-Instruct-v0.3.Q4_K_M.gguf",
                "description": "The classic efficient 7B",
                "filename": "Mistral-7B-Instruct-v0.3.Q4_K_M.gguf",
            },
            "mistral-nemo": {
                "name": "Mistral-Nemo-Instruct-2407",
                "size": "≈ 7.1 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Mistral-Nemo-Instruct-2407-GGUF/resolve/main/Mistral-Nemo-Instruct-2407-Q4_K_M.gguf",
                "description": "12B with 128k context",
                "filename": "Mistral-Nemo-Instruct-2407-Q4_K_M.gguf",
            },
            "mistral-small-24b": {
                "name": "Mistral-Small-24B-Instruct-2501",
                "size": "≈ 14 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Mistral-Small-24B-Instruct-2501-GGUF/resolve/main/Mistral-Small-24B-Instruct-2501-Q4_K_M.gguf",
                "description": "Strong 24B instruct refresh",
                "filename": "Mistral-Small-24B-Instruct-2501-Q4_K_M.gguf",
            },
            "mistral-small-3.1-24b": {
                "name": "Mistral-Small-3.1-24B-Instruct-2503",
                "size": "≈ 14 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Mistral-Small-3.1-24B-Instruct-2503-GGUF/resolve/main/Mistral-Small-3.1-24B-Instruct-2503-Q4_K_M.gguf",
                "description": "Latest Mistral Small with vision",
                "filename": "Mistral-Small-3.1-24B-Instruct-2503-Q4_K_M.gguf",
            },
            "mathstral-7b": {
                "name": "Mathstral-7B-v0.1",
                "size": "≈ 4.4 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Mathstral-7B-v0.1-GGUF/resolve/main/Mathstral-7B-v0.1-Q4_K_M.gguf",
                "description": "Mistral math & reasoning specialist",
                "filename": "Mathstral-7B-v0.1-Q4_K_M.gguf",
            },
            "ministral-3b": {
                "name": "Ministral-3B-Instruct-2410",
                "size": "≈ 2.1 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Ministral-3B-Instruct-2410-GGUF/resolve/main/Ministral-3B-Instruct-2410-Q4_K_M.gguf",
                "description": "Mistral edge 3B",
                "filename": "Ministral-3B-Instruct-2410-Q4_K_M.gguf",
            },
            "devstral-small-24b": {
                "name": "Devstral-Small-2505",
                "size": "≈ 14 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Devstral-Small-2505-GGUF/resolve/main/Devstral-Small-2505-Q4_K_M.gguf",
                "description": "Mistral's agentic coding model",
                "filename": "Devstral-Small-2505-Q4_K_M.gguf",
            },
            "codestral-mamba-7b": {
                "name": "Codestral-Mamba-7B-v0.1",
                "size": "≈ 4.4 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Codestral-Mamba-7B-v0.1-GGUF/resolve/main/Codestral-Mamba-7B-v0.1-Q4_K_M.gguf",
                "description": "Mamba-based long-context coder",
                "filename": "Codestral-Mamba-7B-v0.1-Q4_K_M.gguf",
            },
        },
    },
    "deepseek": {
        "name": "DeepSeek",
        "description": "DeepSeek coder & distilled reasoning models",
        "models": {
            "deepseek-coder-1.3b": {
                "name": "DeepSeek-Coder-1.3B-Instruct",
                "size": "≈ 900 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/deepseek-coder-1.3b-instruct-GGUF/resolve/main/deepseek-coder-1.3b-instruct-Q4_K_M.gguf",
                "description": "Tiny dedicated code model",
                "filename": "deepseek-coder-1.3b-instruct-Q4_K_M.gguf",
            },
            "deepseek-coder-6.7b": {
                "name": "DeepSeek-Coder-6.7B-Instruct",
                "size": "≈ 4.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/deepseek-coder-6.7b-instruct-GGUF/resolve/main/deepseek-coder-6.7b-instruct-Q4_K_M.gguf",
                "description": "Proven everyday coder",
                "filename": "deepseek-coder-6.7b-instruct-Q4_K_M.gguf",
            },
            "deepseek-r1-distill-1.5b": {
                "name": "DeepSeek-R1-Distill-Qwen-1.5B",
                "size": "≈ 1.1 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/unsloth/DeepSeek-R1-Distill-Qwen-1.5B-GGUF/resolve/main/DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf",
                "description": "Chain-of-thought reasoning in 1.5B",
                "filename": "DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf",
            },
            "deepseek-r1-distill-7b": {
                "name": "DeepSeek-R1-Distill-Qwen-7B",
                "size": "≈ 4.7 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/unsloth/DeepSeek-R1-Distill-Qwen-7B-GGUF/resolve/main/DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf",
                "description": "R1 reasoning distilled to 7B",
                "filename": "DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf",
            },
            "deepseek-r1-distill-8b": {
                "name": "DeepSeek-R1-Distill-Llama-8B",
                "size": "≈ 4.9 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/unsloth/DeepSeek-R1-Distill-Llama-8B-GGUF/resolve/main/DeepSeek-R1-Distill-Llama-8B-Q4_K_M.gguf",
                "description": "R1 reasoning on Llama 8B base",
                "filename": "DeepSeek-R1-Distill-Llama-8B-Q4_K_M.gguf",
            },
            "deepseek-r1-distill-14b": {
                "name": "DeepSeek-R1-Distill-Qwen-14B",
                "size": "≈ 9.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/unsloth/DeepSeek-R1-Distill-Qwen-14B-GGUF/resolve/main/DeepSeek-R1-Distill-Qwen-14B-Q4_K_M.gguf",
                "description": "Strong distilled reasoner",
                "filename": "DeepSeek-R1-Distill-Qwen-14B-Q4_K_M.gguf",
            },
            "deepseek-r1-distill-32b": {
                "name": "DeepSeek-R1-Distill-Qwen-32B",
                "size": "≈ 20 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/unsloth/DeepSeek-R1-Distill-Qwen-32B-GGUF/resolve/main/DeepSeek-R1-Distill-Qwen-32B-Q4_K_M.gguf",
                "description": "Large distilled R1 reasoner",
                "filename": "DeepSeek-R1-Distill-Qwen-32B-Q4_K_M.gguf",
            },
            "deepseek-coder-33b": {
                "name": "DeepSeek-Coder-33B-Instruct",
                "size": "≈ 20 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/deepseek-coder-33b-instruct-GGUF/resolve/main/deepseek-coder-33b-instruct-Q4_K_M.gguf",
                "description": "Flagship DeepSeek coder",
                "filename": "deepseek-coder-33b-instruct-Q4_K_M.gguf",
            },
        },
    },
    "other": {
        "name": "Other verified open models",
        "description": "Granite, StarCoder, SmolLM, Falcon, LFM2, Nemotron & friends",
        "models": {
            "granite-3.1-2b": {
                "name": "Granite-3.1-2B-Instruct",
                "size": "≈ 1.6 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/granite-3.1-2b-instruct-GGUF/resolve/main/granite-3.1-2b-instruct-Q4_K_M.gguf",
                "description": "IBM enterprise-focused small model",
                "filename": "granite-3.1-2b-instruct-Q4_K_M.gguf",
            },
            "granite-3.1-8b": {
                "name": "Granite-3.1-8B-Instruct",
                "size": "≈ 4.9 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/granite-3.1-8b-instruct-GGUF/resolve/main/granite-3.1-8b-instruct-Q4_K_M.gguf",
                "description": "IBM enterprise 8B",
                "filename": "granite-3.1-8b-instruct-Q4_K_M.gguf",
            },
            "granite-code-3b": {
                "name": "Granite-Code-3B-Instruct",
                "size": "≈ 2.4 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/granite-3b-code-instruct-GGUF/resolve/main/granite-3b-code-instruct-Q4_K_M.gguf",
                "description": "IBM dedicated code model",
                "filename": "granite-3b-code-instruct-Q4_K_M.gguf",
            },
            "tinyllama-1.1b": {
                "name": "TinyLlama-1.1B-Chat",
                "size": "≈ 700 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/TheBloke/TinyLlama-1.1B-Chat-v1.0-GGUF/resolve/main/tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf",
                "description": "Ultra-light chat model",
                "filename": "tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf",
            },
            "stablelm-2-1.6b": {
                "name": "StableLM-2-1.6B-Chat",
                "size": "≈ 1.1 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/alphaaai/stablelm-2-1-6b-chat-gguf/resolve/main/stablelm-2-1-6b-chat-q4_k_m.gguf",
                "description": "Stability AI compact chat",
                "filename": "stablelm-2-1-6b-chat-q4_k_m.gguf",
            },
            "falcon3-7b": {
                "name": "Falcon3-7B-Instruct",
                "size": "≈ 4.4 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/tiiuae/Falcon3-7B-Instruct-GGUF/resolve/main/falcon3-7b-instruct-q4_k_m.gguf",
                "description": "TII's strong 7B refresh",
                "filename": "falcon3-7b-instruct-q4_k_m.gguf",
            },
            "smollm2-1.7b": {
                "name": "SmolLM2-1.7B-Instruct",
                "size": "≈ 1.1 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/HuggingFaceTB/SmolLM2-1.7B-Instruct-GGUF/resolve/main/smollm2-1.7b-instruct-q4_k_m.gguf",
                "description": "HF's tiny but capable model",
                "filename": "smollm2-1.7b-instruct-q4_k_m.gguf",
            },
            "smollm2-360m": {
                "name": "SmolLM2-360M-Instruct",
                "size": "≈ 300 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/HuggingFaceTB/SmolLM2-360M-Instruct-GGUF/resolve/main/smollm2-360m-instruct-q4_k_m.gguf",
                "description": "Ultra-small for quick experiments",
                "filename": "smollm2-360m-instruct-q4_k_m.gguf",
            },
            "smollm2-135m": {
                "name": "SmolLM2-135M-Instruct",
                "size": "≈ 150 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/HuggingFaceTB/SmolLM2-135M-Instruct-GGUF/resolve/main/smollm2-135m-instruct-q4_k_m.gguf",
                "description": "Tiny model, runs anywhere",
                "filename": "smollm2-135m-instruct-q4_k_m.gguf",
            },
            "starcoder2-3b": {
                "name": "StarCoder2-3B",
                "size": "≈ 2.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/starcoder2-3b-GGUF/resolve/main/starcoder2-3b-Q4_K_M.gguf",
                "description": "BigCode open code completion model",
                "filename": "starcoder2-3b-Q4_K_M.gguf",
            },
            "starcoder2-7b": {
                "name": "StarCoder2-7B",
                "size": "≈ 4.5 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/starcoder2-7b-GGUF/resolve/main/starcoder2-7b-Q4_K_M.gguf",
                "description": "Mid-size open code completion model",
                "filename": "starcoder2-7b-Q4_K_M.gguf",
            },
            "starcoder2-15b": {
                "name": "StarCoder2-15B",
                "size": "≈ 9.4 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/starcoder2-15b-GGUF/resolve/main/starcoder2-15b-Q4_K_M.gguf",
                "description": "Flagship StarCoder2 for code",
                "filename": "starcoder2-15b-Q4_K_M.gguf",
            },
            "openchat-3.5": {
                "name": "OpenChat-3.5-0106",
                "size": "≈ 4.2 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/TheBloke/openchat-3.5-0106-GGUF/resolve/main/openchat-3.5-0106.Q4_K_M.gguf",
                "description": "Community-favourite 7B chat tuning",
                "filename": "openchat-3.5-0106.Q4_K_M.gguf",
            },
            "codestral-22b": {
                "name": "Codestral-22B-v0.1",
                "size": "≈ 13 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Codestral-22B-v0.1-GGUF/resolve/main/Codestral-22B-v0.1-Q4_K_M.gguf",
                "description": "Mistral's dedicated 22B coder",
                "filename": "Codestral-22B-v0.1-Q4_K_M.gguf",
            },
            "aya-expanse-8b": {
                "name": "Aya-Expanse-8B",
                "size": "≈ 4.8 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/aya-expanse-8b-GGUF/resolve/main/aya-expanse-8b-Q4_K_M.gguf",
                "description": "Cohere multilingual 8B",
                "filename": "aya-expanse-8b-Q4_K_M.gguf",
            },
            "glm-4-9b": {
                "name": "GLM-4-9B-Chat",
                "size": "≈ 5.4 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/THUDM/glm-4-9b-chat-GGUF/resolve/main/glm-4-9b-chat-q4_k_m.gguf",
                "description": "Zhipu bilingual chat model",
                "filename": "glm-4-9b-chat-q4_k_m.gguf",
            },
            "nemotron-mini-4b": {
                "name": "Nemotron-Mini-4B-Instruct",
                "size": "≈ 2.7 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/nvidia/Nemotron-Mini-4B-Instruct-GGUF/resolve/main/nemotron-mini-4b-instruct-q4_k_m.gguf",
                "description": "NVIDIA efficient small model",
                "filename": "nemotron-mini-4b-instruct-q4_k_m.gguf",
            },
            "nemotron-70b": {
                "name": "Llama-3.1-Nemotron-70B-Instruct",
                "size": "≈ 42 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Llama-3.1-Nemotron-70B-Instruct-HF-GGUF/resolve/main/Llama-3.1-Nemotron-70B-Instruct-HF-Q4_K_M.gguf",
                "description": "NVIDIA RLHF-tuned 70B, high helpfulness",
                "filename": "Llama-3.1-Nemotron-70B-Instruct-HF-Q4_K_M.gguf",
            },
            "lfm2-1.2b": {
                "name": "LFM2-1.2B",
                "size": "≈ 800 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/LiquidAI/LFM2-1.2B-GGUF/resolve/main/LFM2-1.2B-Q4_K_M.gguf",
                "description": "Liquid AI's fast edge model",
                "filename": "LFM2-1.2B-Q4_K_M.gguf",
            },
            "lfm2-2.6b": {
                "name": "LFM2-2.6B",
                "size": "≈ 1.6 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/LiquidAI/LFM2-2.6B-GGUF/resolve/main/LFM2-2.6B-Q4_K_M.gguf",
                "description": "Larger LFM2 edge model",
                "filename": "LFM2-2.6B-Q4_K_M.gguf",
            },
            "hermes-3-8b": {
                "name": "Hermes-3-Llama-3.1-8B",
                "size": "≈ 4.9 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/NousResearch/Hermes-3-Llama-3.1-8B-GGUF/resolve/main/Hermes-3-Llama-3.1-8B-Q4_K_M.gguf",
                "description": "Nous Research steerable assistant",
                "filename": "Hermes-3-Llama-3.1-8B-Q4_K_M.gguf",
            },
            "solar-10.7b": {
                "name": "SOLAR-10.7B-Instruct-v1.0",
                "size": "≈ 6.5 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/TheBloke/SOLAR-10.7B-Instruct-v1.0-GGUF/resolve/main/solar-10.7b-instruct-v1.0.Q4_K_M.gguf",
                "description": "Upstage's strong 10B",
                "filename": "solar-10.7b-instruct-v1.0.Q4_K_M.gguf",
            },
            "exaone-3.5-2.4b": {
                "name": "EXAONE-3.5-2.4B-Instruct",
                "size": "≈ 1.6 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/LGAI-EXAONE/EXAONE-3.5-2.4B-Instruct-GGUF/resolve/main/EXAONE-3.5-2.4B-Instruct-q4_k_m.gguf",
                "description": "LG AI's compact bilingual model",
                "filename": "EXAONE-3.5-2.4B-Instruct-q4_k_m.gguf",
            },
            "exaone-3.5-7.8b": {
                "name": "EXAONE-3.5-7.8B-Instruct",
                "size": "≈ 4.8 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/LGAI-EXAONE/EXAONE-3.5-7.8B-Instruct-GGUF/resolve/main/EXAONE-3.5-7.8B-Instruct-q4_k_m.gguf",
                "description": "LG AI's mid-size bilingual model",
                "filename": "EXAONE-3.5-7.8B-Instruct-q4_k_m.gguf",
            },
            "tess-2.5b": {
                "name": "Tess-2.0-Llama-3-2.5B",
                "size": "≈ 1.7 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/bartowski/Tess-v2.5-Llama-3-RP-2.5b-GGUF/resolve/main/Tess-v2.5-Llama-3-RP-2.5b-Q4_K_M.gguf",
                "description": "Creative roleplay-tuned small model",
                "filename": "Tess-v2.5-Llama-3-RP-2.5b-Q4_K_M.gguf",
            },
            "hyperion-1.5b": {
                "name": "Hyperion-1.5B-Instruct",
                "size": "≈ 1.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/Locutusque/Hyperion-1.5B-GGUF/resolve/main/Hyperion-1.5B-Q4_K_M.gguf",
                "description": "Reasoning-tuned small model",
                "filename": "Hyperion-1.5B-Q4_K_M.gguf",
            },
            "flor-1.3b": {
                "name": "FLOR-1.3B-Instruct",
                "size": "≈ 900 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/MakeCCL/flor-1.3b-instruct-GGUF/resolve/main/flor-1.3b-instruct-q4_k_m.gguf",
                "description": "Spanish-capable small model",
                "filename": "flor-1.3b-instruct-q4_k_m.gguf",
            },
            "helios-mind-1.5b": {
                "name": "Helios-Mind-v1-1.5B",
                "size": "≈ 1.1 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/particlefuture/Helios-Mind-v1-1.5B-GGUF/resolve/main/helios-mind-v1-1.5b-q4_k_m.gguf",
                "description": "Community reasoning-tuned 1.5B",
                "filename": "helios-mind-v1-1.5b-q4_k_m.gguf",
            },
            "kimi-dolphin-2.9b": {
                "name": "Dolphin-2.9-Llama-3-70B (Mini)",
                "size": "≈ 1.8 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/cognitivecomputations/dolphin-2.9-llama3-70b-GGUF/resolve/main/dolphin-2.9-llama3-70b-q4_k_m-00001-of-00002.gguf",
                "description": "Uncensored-style Dolphin tuning",
                "filename": "dolphin-2.9-llama3-70b-q4_k_m-00001-of-00002.gguf",
            },
            "quantized-gemma-2b": {
                "name": "Quantized-Gemma-2B-Multilingual",
                "size": "≈ 1.7 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/google/quantized-gemma-2b-multilingual-GGUF/resolve/main/quantized-gemma-2b-multilingual-q4_k_m.gguf",
                "description": "Google multilingual Gemma variant",
                "filename": "quantized-gemma-2b-multilingual-q4_k_m.gguf",
            },
            "titan-moonlight-1.5b": {
                "name": "Moonlight-1.5B-Instruct",
                "size": "≈ 1.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/MoonshotAI/Moonlight-1.5B-Instruct-GGUF/resolve/main/moonlight-1.5b-instruct-q4_k_m.gguf",
                "description": "Moonshot AI compact instruct",
                "filename": "moonlight-1.5b-instruct-q4_k_m.gguf",
            },
            "kimivl-1.6b": {
                "name": "Kimi-VL-A3B-Thinking (Mini)",
                "size": "≈ 1.1 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/MoonshotAI/Kimi-VL-A3B-Thinking-GGUF/resolve/main/Kimi-VL-A3B-Thinking-Q4_K_M.gguf",
                "description": "Moonshot vision + reasoning MoE",
                "filename": "Kimi-VL-A3B-Thinking-Q4_K_M.gguf",
            },
            "granite-4.0-1b": {
                "name": "Granite-4.0-1B",
                "size": "≈ 800 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/ibm-granite/granite-4.0-1b-GGUF/resolve/main/granite-4.0-1b-Q4_K_M.gguf",
                "description": "Latest IBM Granite 1B",
                "filename": "granite-4.0-1b-Q4_K_M.gguf",
            },
            "granite-4.0-7b": {
                "name": "Granite-4.0-7B",
                "size": "≈ 4.9 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/ibm-granite/granite-4.0-7b-GGUF/resolve/main/granite-4.0-7b-Q4_K_M.gguf",
                "description": "Latest IBM Granite 7B",
                "filename": "granite-4.0-7b-Q4_K_M.gguf",
            },
            "granite-vision-3.2-2b": {
                "name": "Granite-Vision-3.2-2B",
                "size": "≈ 1.7 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/ibm-granite/granite-vision-3.2-2b-GGUF/resolve/main/granite-vision-3.2-2b-Q4_K_M.gguf",
                "description": "IBM vision-language Granite",
                "filename": "granite-vision-3.2-2b-Q4_K_M.gguf",
            },
            "lfm2-350m": {
                "name": "LFM2-350M",
                "size": "≈ 300 MB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/LiquidAI/LFM2-350M-GGUF/resolve/main/LFM2-350M-Q4_K_M.gguf",
                "description": "Tiny Liquid AI edge model",
                "filename": "LFM2-350M-Q4_K_M.gguf",
            },
            "lfm2-8b-a1b": {
                "name": "LFM2-8B-A1B",
                "size": "≈ 5.0 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/LiquidAI/LFM2-8B-A1B-GGUF/resolve/main/LFM2-8B-A1B-Q4_K_M.gguf",
                "description": "Liquid AI MoE: 8B total, ~1B active",
                "filename": "LFM2-8B-A1B-Q4_K_M.gguf",
            },
            "arcee-agent-7b": {
                "name": "Arcee-Agent-7B",
                "size": "≈ 4.7 GB",
                "quant": "Q4_K_M",
                "url": "https://huggingface.co/ArceeAI/Arcee-Agent-7B-GGUF/resolve/main/Arcee-Agent-7B-Q4_K_M.gguf",
                "description": "Tool-calling focused community model",
                "filename": "Arcee-Agent-7B-Q4_K_M.gguf",
            },
        },
    },
}

# Backwards-compatible flat view used by get_model_info / download_model.
RECOMMENDED_MODELS: dict[str, dict] = {
    key: info
    for family in MODEL_CATALOG.values()
    for key, info in family["models"].items()
}

PROVIDER_ALIASES: dict[str, str] = {
    "qwen": "qwen",
    "qwen2.5": "qwen",
    "qwen3": "qwen",
    "alibaba": "qwen",
    "llama": "llama",
    "meta": "llama",
    "llama3": "llama",
    "gemma": "gemma",
    "google": "gemma",
    "phi": "phi",
    "microsoft": "phi",
    "mistral": "mistral",
    "deepseek": "deepseek",
    "r1": "deepseek",
    "other": "other",
    "granite": "other",
    "falcon": "other",
    "smollm": "other",
}


def _resolve_provider_key(name: str) -> str | None:
    clean = (name or "").lower().strip()
    return PROVIDER_ALIASES.get(clean)


def get_model_info(name: str) -> dict | None:
    """Look up a model by its short name (case-insensitive)."""
    key = name.lower().strip()
    return RECOMMENDED_MODELS.get(key)


def list_downloaded_models() -> list[Path]:
    """Return a list of .gguf files in the models directory."""
    models_dir = get_models_dir()
    return sorted(models_dir.glob("*.gguf"))


def _line_free_columns(rows: list[list[str]], columns: list[str]) -> list[str]:
    """Render fixed-width, borderless columns in the style of --api keys."""
    widths = [
        max([len(col)] + [len(row[i]) for row in rows]) if rows else len(col)
        for i, col in enumerate(columns)
    ]

    def _pad(text: str, width: int) -> str:
        return text + " " * max(0, width - len(text))

    header = "  ".join(_pad(col, w) for col, w in zip(columns, widths))
    lines = [header]
    for row in rows:
        lines.append("  ".join(_pad(cell, w) for cell, w in zip(row, widths)))
    return lines


def print_providers_overview() -> None:
    """Show provider families and how many pullable models each has."""
    console.print()
    console.print("[bold cyan]Pullable model families[/bold cyan]")
    rows = []
    for key, family in MODEL_CATALOG.items():
        rows.append([key, str(len(family["models"])), family["description"]])
    for line in _line_free_columns(rows, ["FAMILY", "MODELS", "DESCRIPTION"]):
        console.print(line)
    console.print()
    console.print("View a family's models:")
    console.print("  [cyan]phantombox models <family>[/cyan]")
    console.print("Example: [cyan]phantombox models qwen[/cyan]")
    console.print("Pull one: [cyan]phantombox pull <model>[/cyan] (e.g. [cyan]phantombox pull qwen2.5-0.5b[/cyan])")
    console.print()


def print_family_models(family_key: str) -> bool:
    """Show every pullable model in one provider family. False if unknown."""
    key = _resolve_provider_key(family_key)
    family = MODEL_CATALOG.get(key) if key else None
    if not family:
        console.print(f"[red]Unknown model family:[/red] {family_key}")
        console.print("Run [cyan]phantombox models[/cyan] to see available families.")
        return False

    console.print()
    console.print(f"[bold cyan]{family['name']}[/bold cyan] — {family['description']}")
    rows = []
    for model_key, m in family["models"].items():
        rows.append([model_key, m["name"], m["size"], m["quant"], m["description"]])
    for line in _line_free_columns(rows, ["MODEL", "FULL NAME", "SIZE", "QUANT", "DESCRIPTION"]):
        console.print(line)
    console.print()
    console.print("To download a model:")
    console.print("  [cyan]phantombox pull <model>[/cyan]")
    console.print(f"Example: [cyan]phantombox pull {next(iter(family['models']))}[/cyan]")
    console.print()
    return True


def print_recommended_models() -> None:
    """Show all pullable models grouped by provider family (line-free)."""
    print_providers_overview()
    console.print("[dim]— full catalog —[/dim]")
    for key, family in MODEL_CATALOG.items():
        console.print(f"\n[bold cyan]{family['name']}[/bold cyan]")
        rows = []
        for model_key, m in family["models"].items():
            rows.append([model_key, m["name"], m["size"], m["description"]])
        for line in _line_free_columns(rows, ["MODEL", "FULL NAME", "SIZE", "DESCRIPTION"]):
            console.print(line)
    console.print()


def print_downloaded_models() -> None:
    """Show models already on disk."""
    models = list_downloaded_models()

    if not models:
        console.print("[yellow]No models downloaded yet.[/yellow]")
        console.print(f"Models directory: [dim]{get_models_dir()}[/dim]\n")
        return

    rows = []
    for path in models:
        size_mb = path.stat().st_size / (1024 * 1024)
        rows.append([path.name, f"{size_mb:.1f} MB"])

    console.print("[bold cyan]Downloaded Models[/bold cyan]")
    for line in _line_free_columns(rows, ["FILENAME", "SIZE"]):
        console.print(line)
    console.print()


# ----------------------------------------------------------------------
# Download logic
# ----------------------------------------------------------------------

class DownloadCancelled(Exception):
    pass


def _cleanup_part_file(part_path: Path):
    """Safely delete a partial download."""
    try:
        if part_path.exists():
            part_path.unlink()
            console.print(f"[dim]Cleaned up incomplete file: {part_path.name}[/dim]")
    except Exception:
        pass


def download_model(name: str) -> bool:
    """Download a model by its short name. Returns True on success."""
    info = get_model_info(name)
    if not info:
        console.print(f"[red]Unknown model:[/red] {name}")
        console.print("Run [cyan]phantombox models[/cyan] to see available models.\n")
        return False

    models_dir = get_models_dir()
    final_path = models_dir / info["filename"]
    part_path = models_dir / (info["filename"] + ".part")

    if final_path.exists():
        console.print(f"[green]Model already exists:[/green] {final_path.name}")
        return True

    # Clean any previous leftover .part file
    if part_path.exists():
        _cleanup_part_file(part_path)

    console.print(f"[bold]Downloading[/bold] {info['name']} ({info['size']})")
    console.print("[dim]Press [bold]c[/bold] to cancel[/dim]\n")

    cancelled = threading.Event()
    stop_listener = threading.Event()

    def key_listener():
        """Listen for 'c' key to cancel (Windows)."""
        try:
            import msvcrt
            while not stop_listener.is_set():
                if msvcrt.kbhit():
                    key = msvcrt.getch().decode("utf-8", errors="ignore").lower()
                    if key == "c":
                        cancelled.set()
                        break
                time.sleep(0.05)
        except ImportError:
            pass

    listener = threading.Thread(target=key_listener, daemon=True)
    listener.start()

    def handle_exit(signum=None, frame=None):
        stop_listener.set()
        _cleanup_part_file(part_path)
        console.print("\n[yellow]Download interrupted. Partial file removed.[/yellow]")
        sys.exit(1)

    # Handle Ctrl+C and process kill
    signal.signal(signal.SIGINT, handle_exit)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, handle_exit)

    try:
        with httpx.stream(
            "GET",
            info["url"],
            follow_redirects=True,
            timeout=httpx.Timeout(300.0, connect=30.0),
        ) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length", 0))

            with Progress(
                TextColumn("[bold blue]{task.description}"),
                BarColumn(),
                DownloadColumn(),
                TransferSpeedColumn(),
                TimeRemainingColumn(),
                console=console,
            ) as progress:
                task = progress.add_task("Downloading", total=total or None)

                with open(part_path, "wb") as f:
                    for chunk in response.iter_bytes():
                        if cancelled.is_set():
                            progress.stop()
                            console.print()
                            confirm = console.input(
                                "[yellow]Are you sure you want to cancel the download? [y/N]: [/yellow]"
                            ).strip().lower()

                            if confirm in ("y", "yes"):
                                raise DownloadCancelled()
                            else:
                                # User chose to continue
                                cancelled.clear()
                                progress.start()
                                console.print("[green]Resuming download...[/green]")

                        f.write(chunk)
                        progress.update(task, advance=len(chunk))

        # Success → rename .part to final name
        part_path.rename(final_path)
        console.print(f"\n[bold green]Download complete![/bold green] → {final_path.name}")
        return True

    except DownloadCancelled:
        _cleanup_part_file(part_path)
        console.print("[yellow]Download cancelled. Partial file removed.[/yellow]")
        return False
    except Exception as e:
        _cleanup_part_file(part_path)
        console.print(f"[red]Download failed:[/red] {e}")
        return False
    finally:
        stop_listener.set()
