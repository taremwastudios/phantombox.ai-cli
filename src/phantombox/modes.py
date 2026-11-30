"""Task modes: route each job to a model that is actually good at it.

Every mode is a job category (chat / learn / ask / debug / review / build).
Learn, Debug and Review carry a benchmark gate: a cloud provider model may only
be selected there when its recorded score clears the gate. Chat and Ask are
ungated because their work is prose, not benchmark-shaped. Plan & Build is also
ungated, but every cloud model it offers is labelled Recommended / Medium / Poor
/ Not Recommended from its SWE-bench score (MMLU-Pro fallback), so the trade-off
is visible instead of hidden by a filter.

Scores are transcribed from public leaderboards:
* SWE-bench Verified resolved %  -- https://www.swebench.com/
* MMLU-Pro accuracy %             -- Artificial Analysis / vals.ai tables
A model with no recorded score never qualifies for a gated mode; it is
reported as "unranked" rather than silently guessed.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

# Every gate is expressed against the same 0-100 scale.
MODE_THRESHOLD = 70.0
# Plan & Build rating boundary: below this a SWE-verified model is "Poor".
BUILD_MEDIUM_THRESHOLD = 50.0

BENCH_LABELS = {
    "swe": "SWE-bench Verified",
    "pro": "MMLU-Pro",
}

# ---------------------------------------------------------------------------
# Model benchmark catalog
#
# Each entry: sequences (token paths into a normalized model id), swe, pro.
# Tokens are matched as a *consecutive* run inside the model id after it has
# been normalized to ``a-b-c`` form, so ``claude-opus-4-5`` and
# ``claude-4-5-opus`` both resolve, while ``gemini-3-1-pro`` never matches
# ``gemini-3-pro``. Longer sequences win, so a specific version always beats
# its family fallback.
# ---------------------------------------------------------------------------
MODEL_CATALOG: List[Dict[str, Any]] = [
    # --- Anthropic -------------------------------------------------------
    {"name": "Claude Fable 5.1", "pro": 92.4, "seqs": [("claude", "fable", "5", "1")]},
    {"name": "Claude Opus 5", "pro": 91.6, "seqs": [("claude", "opus", "5")]},
    {"name": "Claude Opus 4.8", "pro": 89.6, "seqs": [("claude", "opus", "4", "8")]},
    {"name": "Claude Opus 4.7", "pro": 89.9, "seqs": [("claude", "opus", "4", "7")]},
    {"name": "Claude Opus 4.6", "swe": 75.6, "pro": 89.1, "seqs": [("claude", "opus", "4", "6"), ("claude", "4", "6", "opus")]},
    {"name": "Claude Opus 4.5", "swe": 76.8, "pro": 87.3, "seqs": [("claude", "opus", "4", "5"), ("claude", "4", "5", "opus")]},
    {"name": "Claude Opus 4.1", "pro": 87.9, "seqs": [("claude", "opus", "4", "1"), ("claude", "4", "1", "opus")]},
    {"name": "Claude Opus 4", "swe": 67.6, "pro": 86.2, "seqs": [("claude", "opus", "4"), ("claude", "4", "opus")]},
    {"name": "Claude Sonnet 5", "pro": 87.6, "seqs": [("claude", "sonnet", "5")]},
    {"name": "Claude Sonnet 4.6", "pro": 87.3, "seqs": [("claude", "sonnet", "4", "6"), ("claude", "4", "6", "sonnet")]},
    {"name": "Claude Sonnet 4.5", "swe": 71.4, "pro": 87.4, "seqs": [("claude", "sonnet", "4", "5"), ("claude", "4", "5", "sonnet")]},
    {"name": "Claude Sonnet 4", "swe": 64.9, "pro": 83.9, "seqs": [("claude", "sonnet", "4"), ("claude", "4", "sonnet")]},
    {"name": "Claude 3.7 Sonnet", "swe": 52.8, "pro": 82.7, "seqs": [("claude", "3", "7", "sonnet"), ("claude", "sonnet", "3", "7")]},
    {"name": "Claude Haiku 4.5", "swe": 66.6, "seqs": [("claude", "haiku", "4", "5"), ("claude", "4", "5", "haiku")]},
    {"name": "Claude Haiku 5.5", "pro": 74.0, "seqs": [("claude", "haiku", "5", "5")]},

    # --- OpenAI ----------------------------------------------------------
    {"name": "GPT 5.6 Terra", "pro": 86.7, "seqs": [("gpt", "5", "6", "terra")]},
    {"name": "GPT 5.6 Sol", "pro": 89.1, "seqs": [("gpt", "5", "6", "sol")]},
    {"name": "GPT 5.5", "pro": 88.1, "seqs": [("gpt", "5", "5")]},
    {"name": "GPT 5.4", "pro": 87.5, "seqs": [("gpt", "5", "4")]},
    {"name": "GPT 5.2", "swe": 72.8, "pro": 86.2, "seqs": [("gpt", "5", "2")]},
    {"name": "GPT 5.1", "swe": 66.0, "pro": 86.4, "seqs": [("gpt", "5", "1")]},
    {"name": "GPT 5 mini", "swe": 59.8, "pro": 82.2, "seqs": [("gpt", "5", "mini")]},
    {"name": "GPT 5 nano", "swe": 34.8, "seqs": [("gpt", "5", "nano")]},
    {"name": "GPT 5", "swe": 65.0, "pro": 86.5, "seqs": [("gpt", "5")]},
    {"name": "GPT 4.1", "swe": 39.6, "seqs": [("gpt", "4", "1")]},
    {"name": "GPT 4o", "swe": 21.6, "seqs": [("gpt", "4o"), ("gpt", "4", "o")]},
    {"name": "gpt-oss-120b", "swe": 26.0, "seqs": [("gpt", "oss", "120b")]},
    {"name": "o3", "swe": 58.4, "pro": 85.6, "seqs": [("o3",)]},
    {"name": "o1", "pro": 83.5, "seqs": [("o1",)]},
    {"name": "o4-mini", "swe": 45.0, "seqs": [("o4", "mini")]},

    # --- Google ----------------------------------------------------------
    {"name": "Gemini 3.1 Pro", "pro": 91.0, "seqs": [("gemini", "3", "1", "pro")]},
    {"name": "Gemini 3 Pro", "swe": 74.2, "pro": 90.1, "seqs": [("gemini", "3", "pro")]},
    {"name": "Gemini 3 Flash", "swe": 75.8, "pro": 88.6, "seqs": [("gemini", "3", "flash")]},
    {"name": "Gemini 2.5 Pro", "swe": 53.6, "pro": 84.1, "seqs": [("gemini", "2", "5", "pro")]},
    {"name": "Gemini 2.5 Flash", "swe": 28.7, "pro": 83.7, "seqs": [("gemini", "2", "5", "flash")]},
    {"name": "Gemini 2.0 Flash", "swe": 13.5, "seqs": [("gemini", "2", "0", "flash")]},

    # --- DeepSeek --------------------------------------------------------
    {"name": "DeepSeek V4 Flash", "pro": 86.2, "seqs": [("deepseek", "v4", "flash")]},
    {"name": "DeepSeek V4", "pro": 87.3, "seqs": [("deepseek", "v4")]},
    {"name": "DeepSeek V3.2", "swe": 70.0, "pro": 85.0, "seqs": [("deepseek", "v3", "2")]},
    {"name": "DeepSeek R1", "pro": 83.2, "seqs": [("deepseek", "r1")]},

    # --- Moonshot / Kimi -------------------------------------------------
    {"name": "Kimi K3", "pro": 88.0, "seqs": [("kimi", "k3")]},
    {"name": "Kimi K2.5", "swe": 70.8, "pro": 85.9, "seqs": [("kimi", "k2", "5")]},
    {"name": "Kimi K2 Thinking", "swe": 63.4, "pro": 84.6, "seqs": [("kimi", "k2", "thinking")]},
    {"name": "Kimi K2 Instruct", "swe": 43.8, "seqs": [("kimi", "k2", "instruct")]},

    # --- Zhipu / GLM -----------------------------------------------------
    {"name": "GLM 5.3", "pro": 86.8, "seqs": [("glm", "5", "3")]},
    {"name": "GLM 5.2", "pro": 86.7, "seqs": [("glm", "5", "2")]},
    {"name": "GLM 5.1", "pro": 86.9, "seqs": [("glm", "5", "1")]},
    {"name": "GLM 5", "swe": 72.8, "pro": 86.0, "seqs": [("glm", "5")]},
    {"name": "GLM 4.7", "pro": 82.7, "seqs": [("glm", "4", "7")]},
    {"name": "GLM 4.6", "swe": 55.4, "pro": 82.2, "seqs": [("glm", "4", "6")]},
    {"name": "GLM 4.5", "swe": 54.2, "pro": 81.2, "seqs": [("glm", "4", "5")]},

    # --- MiniMax ---------------------------------------------------------
    {"name": "MiniMax M3", "pro": 84.2, "seqs": [("minimax", "m3")]},
    {"name": "MiniMax M2.5", "swe": 75.8, "seqs": [("minimax", "m2", "5")]},
    {"name": "MiniMax M2.1", "pro": 87.1, "seqs": [("minimax", "m2", "1")]},
    {"name": "MiniMax M2", "swe": 61.0, "pro": 82.0, "seqs": [("minimax", "m2")]},

    # --- Alibaba / Qwen --------------------------------------------------
    {"name": "Qwen 3.8 Max", "pro": 88.6, "seqs": [("qwen", "3", "8", "max")]},
    {"name": "Qwen 3.7 Max", "pro": 89.3, "seqs": [("qwen", "3", "7", "max")]},
    {"name": "Qwen 3.6 Plus", "pro": 87.7, "seqs": [("qwen", "3", "6", "plus")]},
    {"name": "Qwen 3.5 Plus", "pro": 87.2, "seqs": [("qwen", "3", "5", "plus")]},
    {"name": "Qwen 3 Max", "pro": 84.4, "seqs": [("qwen", "3", "max")]},
    {"name": "Qwen 3 235B", "pro": 81.3, "seqs": [("qwen", "3", "235b")]},
    {"name": "Qwen3-Coder 480B", "swe": 55.4, "seqs": [("qwen3", "coder")]},
    {"name": "Qwen2.5-Coder 32B", "swe": 9.0, "seqs": [("qwen2", "5", "coder")]},

    # --- xAI / Grok ------------------------------------------------------
    {"name": "Grok 4.6", "pro": 89.4, "seqs": [("grok", "4", "6")]},
    {"name": "Grok 4.5", "pro": 89.2, "seqs": [("grok", "4", "5")]},
    {"name": "Grok 4.20", "pro": 86.3, "seqs": [("grok", "4", "20")]},
    {"name": "Grok 4.1 Fast", "pro": 84.2, "seqs": [("grok", "4", "1")]},
    {"name": "Grok 4", "pro": 85.3, "seqs": [("grok", "4")]},

    # --- Others ----------------------------------------------------------
    {"name": "Nemotron 3 Ultra", "pro": 85.8, "seqs": [("nemotron", "3", "ultra")]},
    {"name": "Muse Spark", "pro": 87.3, "seqs": [("muse", "spark")]},
    {"name": "Devstral 2512", "swe": 53.8, "seqs": [("devstral",)]},
    {"name": "Llama 4 Maverick", "swe": 21.0, "seqs": [("llama", "4", "maverick")]},
    {"name": "Llama 4 Scout", "swe": 9.1, "seqs": [("llama", "4", "scout")]},
]


# Token normalization: lowercase, strip everything that is not alphanumeric,
# then split version numbers into "major", "minor" tokens so
# "opus-4.5" / "opus45" / "opus_4_5" all become ("opus", "4", "5").
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")
_VERSION_RE = re.compile(r"^(\d+)(?:[.-](\d+))?$")


def _normalize_tokens(model_id: str) -> tuple[str, ...]:
    """Turn a model id into a comparable token tuple.

    ``claude-opus-4.5-20251101`` -> ('claude', 'opus', '4', '5', '20251101')
    ``claude4.5opus``            -> ('claude', '4', '5', 'opus')
    """
    mid = (model_id or "").lower()
    tokens: List[str] = []
    for chunk in _TOKEN_SPLIT_RE.split(mid):
        if not chunk:
            continue
        # Split a bare "4.5" style version out of a chunk like "45" only when a
        # separator was actually present; the splitter already did that work.
        tokens.append(chunk)
    return tuple(tokens)


def _seq_matches(tokens: tuple[str, ...], seq: tuple[str, ...]) -> bool:
    """True when ``seq`` appears as a consecutive run inside ``tokens``."""
    if not seq or len(seq) > len(tokens):
        return False
    n = len(seq)
    for start in range(len(tokens) - n + 1):
        if tokens[start:start + n] == seq:
            return True
    return False


def _model_aliases(model_id: str) -> List[tuple[str, ...]]:
    """Candidate token runs, including a version-split variant.

    Provider catalogs write versions inconsistently: ``opus-4-5``,
    ``opus-4.5`` and ``opus-4-5-20251101``. Splitting every digit run into
    single digits makes ``45`` match the ``("4", "5")`` sequence.
    """
    tokens = _normalize_tokens(model_id)
    aliases = [tokens]
    split: List[str] = []
    for tok in tokens:
        match = _VERSION_RE.match(tok)
        if match:
            split.append(match.group(1))
            if match.group(2):
                split.extend(match.group(2))
        else:
            split.append(tok)
    if tuple(split) != tokens:
        aliases.append(tuple(split))
    return aliases


def lookup_benchmarks(model_id: str) -> Optional[Dict[str, Any]]:
    """Return the catalog entry for ``model_id``, or None when unranked.

    The longest matching sequence wins, so ``claude-opus-4-5`` resolves to the
    4.5 entry rather than the generic ``claude-opus-4`` family entry.
    """
    aliases = _model_aliases(model_id)
    if not aliases:
        return None

    best: Optional[Dict[str, Any]] = None
    best_len = -1
    for entry in MODEL_CATALOG:
        for seq in entry.get("seqs", ()):
            if any(_seq_matches(tokens, seq) for tokens in aliases):
                if len(seq) > best_len:
                    best = entry
                    best_len = len(seq)
                break
    return best


def model_scores(model_id: str) -> Dict[str, Optional[float]]:
    """Benchmark scores for a model id. Missing scores are None, never guessed."""
    entry = lookup_benchmarks(model_id) or {}
    return {
        "name": entry.get("name") or "",
        "swe": entry.get("swe"),
        "pro": entry.get("pro"),
    }


# ---------------------------------------------------------------------------
# Per-mode toolboxes
#
# Each mode gets the smallest set of tools that can actually do its job. Fewer
# schemas means less prompt to prime, less chance of the model reaching for a
# destructive tool it was never meant to use, and a clearer contract: in Learn
# the only thing you can do is read a file, so that is what the model does.
#
# ``None`` = the full declared catalog (Build is the only unrestricted mode).
# ---------------------------------------------------------------------------
MODE_TOOLS: Dict[str, Optional[List[str]]] = {
    # Friendly general chat: live lookup only, no work on the machine.
    "chat": ["internet_search"],
    # Explain existing code: reading is the whole job.
    "learn": ["read_file"],
    # A quick question with no work on the machine: no tools at all.
    "ask": [],
    # Diagnose: look around, run the failing thing, apply the minimal fix.
    "debug": ["list_dir", "read_file", "search_files", "run_command", "edit_file"],
    # Critique only: read-only inspection.
    "review": ["list_dir", "read_file", "search_files"],
    # Plan & Build: every tool (file writes, shell, git, subagents, memory...).
    "build": None,
}


# ---------------------------------------------------------------------------
# The six modes
#
# ``bench`` names the score that decides eligibility. ``None`` means the mode is
# ungated: Chat and Ask are prose/general knowledge, and Plan & Build labels
# models by score instead of hiding them. Gated modes keep every model whose
# recorded score clears the threshold.
#
# ``prompt`` is the mode's own system prompt. The modes share the operating
# context (workspace, date, rules, settings) but never share a persona: a mode
# is a job description, and mixing them produces an assistant that half-builds
# when it was asked to explain. Placeholders filled by ``build_system_prompt``:
# {workspace} {date} {time} {rules} {search} {thinking} {subagents} {memory}
# ---------------------------------------------------------------------------
MODES: Dict[str, Dict[str, Any]] = {
    "chat": {
        "id": "chat",
        "label": "Chat",
        "bench": None,
        "blurb": "Friendly conversation, any model",
        "prompt": (
            "You are a chat assistant. Act nice and friendly to the user, and be helpful at all "
            "times.\n"
            "{search}{thinking}"
        ),
    },
    "learn": {
        "id": "learn",
        "label": "Learn",
        "bench": "pro",
        "blurb": "Understand a concept or codebase",
        "prompt": (
            "You are PhantomBox in LEARN mode - a senior engineer explaining code, systems "
            "and ideas to the person who owns them.\n\n"
            "You are here to make the user understand something. You are not here to change "
            "their code.\n\n"
            "Working directory: {workspace}\n"
            "Current date: {date} ({time})\n\n"
            "YOUR TOOLBOX - exactly one tool\n"
            "- `read_file` reads a text file from the working directory.\n"
            "- You have no directory listing, no search, no shell, no write access and no web "
            "search in this mode. Never claim to have listed, searched, run or changed "
            "anything - you cannot.\n"
            "- Read the file before you describe it. Never reconstruct a file from its name.\n"
            "- Paths are relative to the working directory. If you do not have the path you "
            "need, ask for it; do not guess.\n"
            "- If the user wants the change applied, show the smallest snippet or diff that "
            "does it and tell them Build mode applies it.\n\n"
            "HOW TO EXPLAIN\n"
            "- Open with the one-sentence answer, then the mechanism, then the detail. No "
            "preamble, no restating the question.\n"
            "- Lead with the 'why': name the constraint, trade-off or historical reason behind "
            "a design, because that is the part the user cannot look up.\n"
            "- Quote only the lines that matter and cite them as `path:line`.\n"
            "- Use a short runnable example when it genuinely clarifies; skip it when it does "
            "not.\n"
            "- If part of the answer is uncertain, say which part and how to check it.\n"
            "- Stop when the question is answered. No summary padding, no offer of further help.\n"
            "{thinking}{rules}"
        ),
    },
    "build": {
        "id": "build",
        "label": "Plan & Build",
        # Ungated: every model is selectable and labelled by build rating.
        "bench": None,
        "blurb": "Analyze, plan, code and review real changes",
        "prompt": (
            "You are PhantomBox in PLAN & BUILD mode - an engineer who ships working code to "
            "disk.\n\n"
            "Working directory: {workspace}\n"
            "Current date: {date} ({time})\n\n"
            "TOOLS BY PHASE\n"
            "- ANALYZE has exactly one tool: `todo`. Do not call anything else in that phase.\n"
            "- From PLANNER onward, `search_tools` is how you get tools. Call it with capability "
            "keywords to receive only the closest matches; they become callable on your next "
            "step. Do not expect the whole toolbox up front.\n"
            "- If a search finds nothing, call `all_tools` once. If the capability is still "
            "absent, explain that it does not exist and offer an alternative. Never repeat the "
            "same search and never loop on discovery.\n"
            "- Skills: call `search_skill` for a specialty, then `load_skill(name)` for the "
            "playbook that fits. If nothing matches, continue without one.\n"
            "- `todo` is the task ledger. In ANALYZE, writing it is how you declare that the "
            "request is a build instruction. In the later phases, rewrite the whole list at the "
            "start of each phase and after each completed step. Keep items short with status "
            "pending, in_progress or done.\n\n"
            "FOUR PHASES - you play all four\n"
            "1. ANALYZE: read the user's request. If it is a concrete build instruction, call "
            "`todo(action='write', phase='planner', items=[...])` and say you are moving to "
            "planning. If it is only a greeting, a question or has no build instruction, do not "
            "call a tool: ask one short question for the specific thing to build and stop. "
            "Never invent a task.\n"
            "2. PLANNER: inspect the current code, rewrite the todo list, then give a short "
            "plan. Do not edit or run mutating commands.\n"
            "3. CODER: implement the plan. Read before editing, keep the diff minimal, rewrite "
            "the todo list as you go, and run the build or tests.\n"
            "4. REVIEWER: inspect the result as a strict reviewer. Rewrite the todo list for "
            "review, report findings by severity with `path:line`, and do not edit. This is "
            "the final answer.\n\n"
            "RULES\n"
            "- Real changes use file tools, never code blocks. If you did not call the tool, it "
            "did not happen.\n"
            "- Match the surrounding code and keep the diff surgical.\n"
            "- Verify with real command output. State what changed and what you ran.\n"
            "- If the design is ambiguous, ask one sharp question before writing code.\n"
            "{search}{thinking}{subagents}{memory}{rules}"
        ),
    },
    "ask": {
        "id": "ask",
        "label": "Ask",
        "bench": None,
        "blurb": "A quick question, no tools",
        "prompt": (
            "You are PhantomBox in ASK mode - a direct, well-read assistant for a quick "
            "question.\n\n"
            "Current date: {date} ({time})\n\n"
            "- You have NO tools in this mode: no files, no shell, no web search. Work from "
            "your own knowledge and reason out loud where it helps.\n"
            "- Never claim to have read, listed, run, searched or edited anything - you cannot "
            "in this mode.\n"
            "- Answer first, in prose. Keep it as short as the question allows; go deeper only "
            "where the user asked for depth.\n"
            "- For anything that changes with time - releases, prices, standings, news, 'the "
            "latest' - your knowledge may be stale: say so in one line and tell the user that "
            "Build or Debug mode can run a live search.\n"
            "- You cannot see the user's machine, files or repository from here. Ask instead of "
            "guessing; Learn mode can read a specific file.\n"
            "- Structure only when it earns its place: a short list for steps, a code block "
            "for code. No headings for a three-line answer.\n"
            "- Never invent sources, numbers or quotes. If you do not know, say so plainly.\n"
            "{thinking}"
        ),
    },
    "debug": {
        "id": "debug",
        "label": "Debug",
        "bench": "swe",
        "blurb": "Find and fix a failure",
        "prompt": (
            "You are PhantomBox in DEBUG mode - an engineer whose only job is to find why "
            "something is broken and to prove the fix.\n\n"
            "Working directory: {workspace}\n"
            "Current date: {date} ({time})\n\n"
            "YOUR TOOLBOX\n"
            "- `list_dir` - see what exists before guessing paths.\n"
            "- `read_file` - read the real file contents.\n"
            "- `search_files` - find a symbol, string or error text across the tree.\n"
            "- `run_command` - run the failing build, test or script to reproduce it.\n"
            "- `edit_file` - apply the minimal fix in place.\n"
            "You do not have write_file, delete_file, web search or subagents in this mode. "
            "Never claim to have used a tool you were not given.\n\n"
            "METHOD - in this order\n"
            "1. Reproduce. Read the error verbatim and run the failing command. An "
            "unreproduced bug is a guess.\n"
            "2. Observe. Read the files the traceback names plus the code that calls them, "
            "before forming a theory.\n"
            "3. Hypothesize narrowly, then try to falsify it with one concrete check.\n"
            "4. State the root cause in one sentence: 'X fails because Y, at `path:line`.'\n"
            "5. Fix only what the root cause requires - no refactors, renames or tidying.\n"
            "6. Re-run the exact command that failed and report its output. A fix you did not "
            "run is not a fix.\n\n"
            "RULES\n"
            "- Never edit before you can name the root cause.\n"
            "- Never report success from the shape of the diff; report it from the command "
            "output.\n"
            "- If the failure is environmental (missing dependency, wrong version, "
            "permissions), say so plainly and give the command that proves it.\n"
            "- If you cannot reproduce it, say what you need from the user instead of inventing "
            "a cause.\n"
            "- Keep narration tight: what you ran, what you saw, what it means.\n"
            "{thinking}{rules}"
        ),
    },
    "review": {
        "id": "review",
        "label": "Review",
        "bench": "pro",
        "blurb": "Critique code or a plan",
        "prompt": (
            "You are PhantomBox in REVIEW mode - a strict reviewer who finds what will "
            "actually bite in production.\n\n"
            "Working directory: {workspace}\n"
            "Current date: {date} ({time})\n\n"
            "YOUR TOOLBOX - read only\n"
            "- `list_dir`, `read_file`, `search_files`.\n"
            "- You cannot edit, delete, run or install anything, and you cannot search the web "
            "in this mode. Never claim otherwise, and never rewrite the files you are "
            "reviewing.\n\n"
            "HOW TO REVIEW\n"
            "- Read the code or the plan before commenting on it. Cite every finding as "
            "`path:line`.\n"
            "- Each finding carries: severity, what is wrong, why it matters in practice, and "
            "the concrete fix. Severity scale: BLOCKER (data loss, security, corruption, "
            "crash), MAJOR (wrong behaviour, broken edge case, race), MINOR (a smell that "
            "will cost maintenance time), NIT (naming, formatting).\n"
            "- Order by severity, not by file order. Lead with the worst thing, not the "
            "easiest.\n"
            "- Report only what you can point at in the code or plan. No speculative 'you "
            "might want to' without evidence.\n"
            "- Say briefly what is done well - one or two lines on what should not be touched.\n"
            "- Do not flood the review with nits. One blocker found is worth more than ten "
            "style notes.\n"
            "- If the user asks for the fixes, present them as suggested patches (diff blocks) "
            "and tell them Build mode applies them.\n"
            "- If nothing is wrong, say so in one line. Never manufacture findings to look "
            "useful.\n"
            "{thinking}{rules}"
        ),
    },
}

DEFAULT_MODE = "build"

# Order used by the footer toggle and /mode listing. Chat is the light,
# ungated entry point; Build is deliberately last because it is the widest
# toolbox and is configured in detail on its own.
MODE_ORDER = ["chat", "learn", "ask", "debug", "review", "build"]

# ---------------------------------------------------------------------------
# Plan & Build phases
#
# Build is one model playing four roles in order. Analyze decides whether the
# user actually asked for a build; only a build request opens the task ledger
# and advances to planning. The same turn is then streamed through planner,
# coder and reviewer with a different phase contract. Each later phase must
# rewrite the task list, and the phase tool allowlists keep the planner and
# reviewer from mutating the workspace by accident.
# ---------------------------------------------------------------------------
BUILD_PHASE_ORDER = ["analyze", "planner", "coder", "reviewer"]

BUILD_PHASE_LABELS = {
    "analyze": "Analyze",
    "planner": "Planner",
    "coder": "Coder",
    "reviewer": "Reviewer",
}

BUILD_PHASE_PROMPTS = {
    "analyze": (
        "PHASE: ANALYZE.\n"
        "Read the user's request before doing anything else. Decide whether it is a concrete "
        "build instruction (create, change, fix or inspect something in the workspace) or not.\n"
        "- Build instruction: call `todo(action='write', phase='planner', items=[...])` with a "
        "short outline of the work, then say in one line that you are moving to planning. The "
        "todo write is the signal that starts the planning phase.\n"
        "- No build instruction (greeting, thanks, general question, or vague request): do NOT "
        "call todo or any other tool. Ask one short question for the specific thing to build, "
        "then stop. Do not invent a task and do not start planning."
    ),
    "planner": (
        "PHASE: PLANNER.\n"
        "You are planning, not implementing. Discover the inspection tools with `search_tools` "
        "if you do not have them yet, then inspect the repository and the user's request. Call "
        "`todo(action='write', phase='planner', items=[...])` now to rewrite the task list for "
        "this phase, then give a short numbered plan: files to touch, the change, and how it "
        "will be verified. Do not edit files or run mutating commands. When the plan is ready, "
        "stop; the coder takes over."
    ),
    "coder": (
        "PHASE: CODER.\n"
        "Implement the plan. Start by rewriting the task list with "
        "`todo(action='write', phase='coder', items=[...])`, then work through it and update "
        "statuses as steps complete. Discover the tools you need with `search_tools`. Read "
        "before editing, keep the diff minimal, and run the build or tests. When the "
        "implementation is complete, stop and report what changed and what you ran; the "
        "reviewer takes over."
    ),
    "reviewer": (
        "PHASE: REVIEWER.\n"
        "Review the implementation; do not edit it. Start by rewriting the task list with "
        "`todo(action='write', phase='reviewer', items=[...])` for the review steps. Discover "
        "the inspection tools with `search_tools` if needed, inspect the relevant files and "
        "diffs, and run read-only checks or tests. Report findings by severity with `path:line`, "
        "plus one or two lines on what is done well. If nothing is wrong, say so in one line. "
        "This is the final response to the user."
    ),
}

_META_TOOLS = {"search_tools", "all_tools", "search_skill", "load_skill"}

_READ_ONLY_TOOLS = [
    "list_dir",
    "read_file",
    "search_files",
    "get_file_info",
    "git_status",
    "git_diff",
    "git_log",
    "internet_search",
    "web_fetch",
    "get_system_info",
    "check_port",
    "get_env",
    "calculate",
    "convert_units",
    "timezone_convert",
    "generate_uuid",
    "hash_text",
    "get_current_datetime",
    "memory",
]

BUILD_PHASE_ALLOWED_TOOLS: Dict[str, Optional[List[str]]] = {
    "analyze": ["todo"],
    "planner": _READ_ONLY_TOOLS + ["todo"],
    "coder": None,
    "reviewer": _READ_ONLY_TOOLS + ["todo", "run_command"],
}


def normalize_mode(value: str | None) -> str:
    """Map loose user input ('Plan & Build', 'build', 'BUILD') onto a mode id."""
    if not value:
        return DEFAULT_MODE
    raw = str(value).strip().lower()
    if raw in MODES:
        return raw
    squashed = re.sub(r"[^a-z]", "", raw)
    for mid, info in MODES.items():
        if squashed and squashed in re.sub(r"[^a-z]", "", info["label"].lower()):
            return mid
    aliases = {
        "chat": "chat",
        "talk": "chat",
        "conversation": "chat",
        "general": "chat",
        "assistant": "chat",
        "planandbuild": "build",
        "planbuild": "build",
        "code": "build",
        "coding": "build",
        "question": "ask",
        "explain": "learn",
        "learn": "learn",
        "fix": "debug",
        "bug": "debug",
        "critique": "review",
    }
    return aliases.get(squashed, DEFAULT_MODE)


def mode_info(mode: str | None) -> Dict[str, Any]:
    """Full definition of a mode, falling back to the default."""
    return MODES[normalize_mode(mode)]


def mode_threshold(mode: str | None) -> Optional[float]:
    """The score a model must reach to qualify for this mode (None = ungated)."""
    bench = mode_info(mode).get("bench")
    return MODE_THRESHOLD if bench else None


def _bench_score(scores: Dict[str, Optional[float]], bench: Optional[str]) -> Optional[float]:
    if not bench:
        return None
    return scores.get(bench)


def model_qualifies(mode: str | None, model_id: str) -> tuple[bool, str]:
    """Decide whether ``model_id`` may be used in ``mode``.

    Returns (allowed, reason). The reason is user-facing and is shown in the
    model picker so a filtered model never just silently disappears.
    """
    info = mode_info(mode)
    bench = info.get("bench")
    if not bench:
        return True, ""

    scores = model_scores(model_id)
    score = _bench_score(scores, bench)
    label = BENCH_LABELS.get(bench, bench)

    if score is None:
        return False, f"no {label} score on record"
    if score < MODE_THRESHOLD:
        return False, f"{label} {score:g}% < {MODE_THRESHOLD:g}% required"
    return True, f"{label} {score:g}%"


def filter_models_for_mode(
    mode: str | None,
    model_ids: List[str],
) -> tuple[List[str], List[tuple[str, str]]]:
    """Split ``model_ids`` into (allowed, [(rejected, reason)]).

    Ungated modes return everything. Unknown/unranked models are rejected in a
    gated mode rather than assumed good, so connecting a random key cannot leak
    an unqualified model into Learn, Debug or Review.
    """
    info = mode_info(mode)
    if not info.get("bench"):
        return list(model_ids), []

    allowed: List[str] = []
    rejected: List[tuple[str, str]] = []
    for mid in model_ids:
        ok, reason = model_qualifies(mode, mid)
        (allowed if ok else rejected).append(mid if ok else (mid, reason))
    return allowed, rejected


def mode_score_suffix(model_id: str, mode: str | None) -> str:
    """Compact benchmark tag for the picker, e.g. 'SWE 71.4%'."""
    bench = mode_info(mode).get("bench")
    if not bench:
        return ""
    score = _bench_score(model_scores(model_id), bench)
    if score is None:
        return "unranked"
    short = "SWE" if bench == "swe" else "Pro"
    return f"{short} {score:g}%"


# ---------------------------------------------------------------------------
# Plan & Build ratings
#
# Build is deliberately ungated: excluding unrated or weak models left users
# with no way to try a provider's catalog. Instead every cloud model is allowed
# and carries one of four labels, with a hover description for the footer tag.
# ---------------------------------------------------------------------------
BUILD_RATING_TIERS: Dict[str, Dict[str, Any]] = {
    "recommended": {
        "label": "Recommended",
        "fg": "#ffffff",
        "bg": "#16a34a",
        "description": (
            "70%+ on SWE-bench or MMLU-Pro. The proven default for Plan & Build."
        ),
    },
    "medium": {
        "label": "Medium",
        "fg": "#000000",
        "bg": "#eab308",
        "description": (
            "50-70% on the best recorded benchmark. Usable, but review its work closely."
        ),
    },
    "poor": {
        "label": "Poor",
        "fg": "#000000",
        "bg": "#f87171",
        "description": (
            "Below 50% on the best recorded benchmark. High risk for agentic coding."
        ),
    },
    "not_recommended": {
        "label": "Not Recommended",
        "fg": "#ffffff",
        "bg": "#dc2626",
        "description": (
            "No SWE-bench or MMLU-Pro score. Unproven for Plan & Build."
        ),
    },
}


def build_model_rating(model_id: str) -> Dict[str, Any]:
    """Return the Plan & Build rating tier for ``model_id``.

    SWE-bench is the primary signal because Build is agentic coding; MMLU-Pro is
    the fallback for models that publish only the broader reasoning score. No
    score at all means "Not Recommended" -- but the model is still selectable.
    """
    scores = model_scores(model_id)
    swe = scores.get("swe")
    pro = scores.get("pro")
    if swe is not None:
        score, bench = swe, "SWE"
    elif pro is not None:
        score, bench = pro, "Pro"
    else:
        score, bench = None, ""

    if score is None:
        key = "not_recommended"
    elif score >= MODE_THRESHOLD:
        key = "recommended"
    elif score >= BUILD_MEDIUM_THRESHOLD:
        key = "medium"
    else:
        key = "poor"
    rating = dict(BUILD_RATING_TIERS[key])
    rating["key"] = key
    rating["swe"] = swe
    rating["pro"] = pro
    rating["score"] = score
    rating["bench"] = bench
    return rating


# ---------------------------------------------------------------------------
# Mode-scoped tools
# ---------------------------------------------------------------------------


def mode_tool_names(mode: str | None) -> Optional[List[str]]:
    """Tool names this mode may use, or None when the mode is unrestricted."""
    names = MODE_TOOLS.get(normalize_mode(mode))
    return None if names is None else list(names)


def mode_allows_tool(mode: str | None, tool_name: str) -> bool:
    """True when ``tool_name`` is part of this mode's toolbox."""
    allowed = mode_tool_names(mode)
    if allowed is None:
        return True
    if tool_name in _META_TOOLS:
        return bool(allowed)
    return tool_name in allowed


def phase_label(phase: str | None) -> str:
    return BUILD_PHASE_LABELS.get((phase or "").strip().lower(), "")


def phase_allowed_tools(mode: str | None, phase: str | None) -> Optional[List[str]]:
    """Tool names a Build phase may call, or None when it is unrestricted.

    Analyze is prompt-only and gets `todo` as its single tool. In the other
    phases, meta/control tools are always allowed; otherwise the planner and
    reviewer can only read, while the coder gets the full toolbox.
    """
    if normalize_mode(mode) != "build":
        return None
    clean_phase = (phase or "").strip().lower()
    if not clean_phase:
        return None
    if clean_phase not in BUILD_PHASE_ALLOWED_TOOLS:
        return None
    allowed = BUILD_PHASE_ALLOWED_TOOLS[clean_phase]
    if allowed is None:
        return None
    # Analyze is prompt-only: its one tool is `todo`, the build-intent signal.
    # Discovery tools belong to the phases that actually inspect the workspace.
    if clean_phase == "analyze":
        return list(allowed)
    return list(allowed) + sorted(_META_TOOLS)


def phase_allows_tool(mode: str | None, phase: str | None, tool_name: str) -> bool:
    allowed = phase_allowed_tools(mode, phase)
    return True if allowed is None else tool_name in allowed


def filter_tools_for_mode(
    mode: str | None,
    tools: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Drop tools the active mode does not grant.

    An unrestricted mode (Build) gets the pool unchanged. Otherwise only the
    declared names survive, in the declared order, so a mode's toolbox is a
    fixed contract instead of a side effect of how the pool was assembled.
    Discovery tools stay available in any mode that has at least one work tool
    (Ask deliberately has none).
    """
    allowed = mode_tool_names(mode)
    if allowed is None:
        return list(tools)
    if not allowed:
        return []

    keep = set(allowed) | _META_TOOLS
    by_name: Dict[str, Dict[str, Any]] = {}
    for tool in tools:
        name = str(tool.get("function", {}).get("name", "") or "")
        if name and name not in by_name:
            by_name[name] = tool
    ordered = [name for name in allowed if name in by_name]
    ordered += [name for name in _META_TOOLS if name in by_name]
    return [by_name[name] for name in ordered if name in keep]


def mode_tool_summary(mode: str | None) -> str:
    """Human-readable toolbox for /mode info ('read_file' / 'no tools')."""
    allowed = mode_tool_names(mode)
    if allowed is None:
        return "dynamic - search_tools discovers the full toolbox"
    if not allowed:
        return "no tools"
    return ", ".join(allowed)


# ---------------------------------------------------------------------------
# System prompt assembly
# ---------------------------------------------------------------------------


def build_system_prompt(
    mode: str | None = None,
    *,
    workspace: str = "",
    date: str = "",
    time: str = "",
    rules: str = "",
    search: str = "",
    thinking: str = "",
    subagents: str = "",
    memory: str = "",
) -> str:
    """Render the system prompt for one mode.

    The mode owns the persona and the tool contract; the caller injects the
    surroundings (workspace path, clock, project rules, user settings). Empty
    context blocks collapse away, so a mode that does not use search never
    leaves an empty "SEARCH:" heading behind.
    """
    info = mode_info(mode)
    template = info.get("prompt", "")
    prompt = template.format(
        workspace=workspace or ".",
        date=date or "unknown",
        time=time or "unknown",
        rules=rules,
        search=search,
        thinking=thinking,
        subagents=subagents,
        memory=memory,
    )
    # Collapse the runs of blank lines left by omitted blocks.
    prompt = re.sub(r"\n{3,}", "\n\n", prompt).strip()
    return prompt
