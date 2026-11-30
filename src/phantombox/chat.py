"""Modern chat UI using Textual – OpenCode terminal style."""

from __future__ import annotations

import asyncio
import base64
import datetime
import json
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# Force UTF-8 on Windows
if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import httpx
from rich.markdown import Markdown
from textual import events, work
from textual.app import App, ComposeResult
from textual.color import Color
from textual.containers import Container, VerticalScroll, Horizontal, Grid
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Static, Label, OptionList, TextArea, Input, Button
from textual.widgets.option_list import Option

from phantombox.runtime import list_running, start_model
from phantombox.models import list_downloaded_models, RECOMMENDED_MODELS
from phantombox.config import (
    load_config,
    set_config_val,
    reset_config_val,
    DEFAULT_CONFIG,
    set_active_session,
)
from phantombox.env import (
    get_workspace_dir,
    set_workspace_dir,
    get_default_project_dir,
)
from phantombox.sessions import (
    init_sessions_db,
    create_session,
    save_chat_session,
    load_chat_session,
    list_saved_sessions,
    delete_chat_session,
    rename_session,
    set_session_project_dir,
    estimate_token_count,
)
from phantombox.provider_icons import (
    get_provider_icon_markup,
    get_model_short_name,
)
from phantombox.tools import (
    check_tool_permission,
    execute_tool,
)
from phantombox.formatted_tools import (
    META_TOOL_NAMES,
    activate_tools_from_result,
    get_initial_tool_definitions,
)
from phantombox import todos as todo_store
from phantombox.context import (
    check_context_limit,
    estimate_tokens_from_messages,
    get_context_marker_info,
)
from phantombox.providers import (
    fetch_cached_or_default_models,
    fetch_provider_models,
    format_model_display_name,
    get_all_providers,
    get_provider,
    get_provider_key,
    is_provider_connected,
    list_connected_providers,
    parse_model_identifier,
    set_provider_key,
    stream_chat_deltas,
)

from phantombox import branding
from phantombox.modes import (
    BENCH_LABELS,
    BUILD_PHASE_ORDER,
    BUILD_PHASE_PROMPTS,
    DEFAULT_MODE,
    MODES,
    MODE_ORDER,
    MODE_THRESHOLD,
    build_model_rating,
    build_system_prompt,
    filter_models_for_mode,
    filter_tools_for_mode,
    mode_info,
    mode_score_suffix,
    mode_tool_summary,
    model_qualifies,
    normalize_mode,
    phase_allowed_tools,
    phase_label,
)

# Interactive commands (/server scan, sign-in…) wait inside
# _await_prompt_answer for the line the user types next. A line typed while the
# command is still busy (scan result printing, terminal focus shifting) is
# buffered and used when the prompt is set up, but only within this window, so
# an old message is never silently swallowed as an answer.
_PROMPT_GRACE_SECONDS = 60.0
# Sentinel returned by _await_prompt_answer when Esc cancels the prompt.
_PROMPT_CANCELLED = "\x00cancelled"
# host or host:port typed at the scan prompt (manual connect fallback).
# A bare word is NOT an address here: a typo at the prompt must not be sent
# to the connect flow as "host", it re-prompts.
_HOSTPORT_RE = re.compile(r"^[\w-]+(\.[\w-]+)*:?\d*$")
# Text that counts as an answer even while a prompt is open and starts with '/'.
_PROMPT_ANSWER_RE = re.compile(
    r"^(y|n|yes|no|[gG]?\d{1,3}|[\w.-]+(:\d{1,5})?)$",
    re.IGNORECASE,
)

# Starter prompts shown as rounded, differently-coloured chips on the welcome
# screen (replaces the old one-line help text). (label, prompt, colour)

WELCOME_CHIPS = [
    ("Tour code", "Give me a tour of this project: what it does, how it is structured, and where the entry points are.", "#58a6ff"),
    ("Script it", "Write a Python script that organises files in my workspace by type, and save it to disk.", "#3fb950"),
    ("Fix a bug", "Help me debug an issue. Ask me for the error message and the relevant file, then propose a fix.", "#f97316"),
    ("Summarise", "Read the file I name and give me a short, structured summary of what it does.", "#a371f7"),
    ("Web search", "Search the web for the latest on a topic I give you and summarise the key points with sources.", "#eab308"),
    ("Models", "Compare the models I have connected for coding, speed and cost, and recommend one.", "#2dd4bf"),
    ("Email", "Draft a short, professional email for the situation I describe.", "#ec4899"),
    ("Plan", "Help me break a project down into milestones and concrete next steps.", "#f43f5e"),
    ("Review", "Review the code I paste for bugs, clarity and performance, and suggest specific changes.", "#8b949e"),
    ("Setup", "Show me how to connect a provider with /providers --connect and verify my routes with /phantombox --routes.", "#d29922"),
]


class PromptArea(TextArea):
    """Prompt input with Enter=send, Shift+Enter=newline and ↑/↓ history.

    Behaviour (see also the prompt-box documentation in README / chat docstring):

    * ``Enter``            submits and clears the box.
    * ``Shift+Enter``      inserts a newline.
    * ``Up`` / ``Down``    step through previously sent messages. History is only
      engaged when the cursor is on the *first* line (Up) or the *last* line
      (Down), so normal multi-line cursor movement still works inside a long
      draft — this is how modern chat UIs behave.
    * The widget grows with its content (see ``on_text_area_changed``) up to a
      configurable maximum, then scrolls internally instead of pushing the
      layout off-screen.

    The owning app calls ``set_history()`` whenever a message is sent.
    """

    # Height budget: content rows plus 1 blank padding row. Both boxes start at
    # MIN_LINES (5) so the welcome and docked cards keep matching heights.
    MIN_LINES = 4
    MAX_LINES = 12

    class Submitted(Message):
        def __init__(self, value: str) -> None:
            super().__init__()
            self.value = value

    def __init__(self, placeholder: str = "", **kwargs) -> None:
        super().__init__(placeholder=placeholder, **kwargs)
        self.show_line_numbers = False
        self._history: List[str] = []
        self._history_index: Optional[int] = None   # None = live draft
        self._draft: str = ""                        # draft saved when browsing

    # -- history ---------------------------------------------------------
    def set_history(self, history: List[str]) -> None:
        self._history = list(history)
        self._history_index = None

    def _restore_draft(self) -> None:
        self.load_text(self._draft)
        self.move_cursor(self.document.end)

    def _browse_history(self, delta: int) -> None:
        """Move through history by ``delta`` (-1 = older, +1 = newer)."""
        if not self._history:
            return
        if self._history_index is None:
            if delta > 0:
                return  # already at the newest entry / live draft
            self._draft = self.text
            self._history_index = len(self._history) - 1
        else:
            self._history_index += delta

        if self._history_index >= len(self._history):
            self._history_index = None
            self._restore_draft()
            return
        if self._history_index < 0:
            self._history_index = 0

        self.load_text(self._history[self._history_index])
        self.move_cursor(self.document.end)

    # -- key handling ----------------------------------------------------
    async def _on_key(self, event: events.Key) -> None:
        if event.key in ("enter", "ctrl+j"):
            event.prevent_default()
            event.stop()
            val = self.text.strip()
            self.load_text("")
            self.styles.height = self._height_for_lines(1)
            self.post_message(self.Submitted(val))
            return
        if event.key == "shift+enter":
            event.prevent_default()
            event.stop()
            self.insert("\n")
            return

        if event.key == "up" and self._history:
            row = self.selection.start[0]
            if row == 0:
                event.prevent_default()
                event.stop()
                self._browse_history(-1)
                return
        if event.key == "down" and (self._history_index is not None):
            row = self.selection.start[0]
            if row >= self.document.line_count - 1:
                event.prevent_default()
                event.stop()
                self._browse_history(+1)
                return

        await super()._on_key(event)

    # -- flexing ---------------------------------------------------------
    def _height_for_lines(self, line_count: int) -> int:
        """Outer widget height for a given number of content lines.

        One extra row of breathing room keeps the text off the card's border,
        matching the reference prompt box.
        """
        visible = max(self.MIN_LINES, min(line_count, self.MAX_LINES))
        return visible + 1

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        # Counting *visual* rows (wrapped lines) rather than hard newlines means
        # a long single-line message grows the box too, as modern chat UIs do.
        width = max(10, self.size.width - 2)
        visual_rows = 0
        for line in event.text_area.text.split("\n"):
            visual_rows += max(1, -(-len(line) // width))
        self.styles.height = self._height_for_lines(visual_rows)


class SpinnerThinking(Static):
    """Animated braille spinner widget beside Thinking indicator."""

    FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]

    def __init__(self, color: str = "#f97316", label_text: str = "Thinking…", **kwargs) -> None:
        self.label_text = label_text
        super().__init__(f"⠋ {label_text}", classes="thinking-text", **kwargs)
        self._frame_idx = 0
        self.spinner_color = color

    def on_mount(self) -> None:
        if self.spinner_color:
            self.styles.color = self.spinner_color
        self.set_interval(0.08, self._next_frame)

    def set_label(self, text: str) -> None:
        """Change the text next to the spinner without restarting it."""
        self.label_text = text
        self.update(f"{self.FRAMES[self._frame_idx]} {text}")

    def _next_frame(self) -> None:
        self._frame_idx = (self._frame_idx + 1) % len(self.FRAMES)
        self.update(f"{self.FRAMES[self._frame_idx]} {self.label_text}")


class ModelPickerModal(ModalScreen[str | None]):
    """Hierarchical modal screen: Providers -> Individual Models."""

    DEFAULT_CSS = """
    ModelPickerModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.75);
    }

    #picker-container {
        width: 86;
        max-height: 26;
        background: #0d1117;
        border: none;
        padding: 1 2;
    }

    #picker-title {
        color: #58a6ff;
        text-style: bold;
        text-align: center;
        margin-bottom: 1;
    }

    #picker-options {
        background: transparent;
        border: none;
        height: auto;
        max-height: 18;
    }

    #picker-options > .option-list--option {
        background: #161b22;
        padding: 0 2;
        margin-bottom: 1;
    }

    #picker-options > .option-list--option-highlighted {
        background: #21262d;
    }

    #picker-help {
        color: #8b949e;
        text-align: center;
        margin-top: 1;
    }
    """

    BINDINGS = [
        ("escape", "handle_back_or_cancel", "Back/Cancel"),
        ("enter", "select_current", "Select"),
    ]

    def __init__(
        self,
        current_model: str,
        provider_groups: dict[str, dict[str, Any]],
        theme_color: str = "#f97316",
    ):
        super().__init__()
        self.current_model = current_model
        self.provider_groups = provider_groups
        self.theme_color = theme_color
        self.current_view = "providers"
        self.selected_provider_id: str | None = None

    def compose(self) -> ComposeResult:
        with Container(id="picker-container"):
            yield Static("Select Model Provider", id="picker-title")
            yield OptionList(id="picker-options")
            yield Static("Enter / Click: Select  •  Esc: Close  •  ↑/↓: Navigate", id="picker-help")

    def on_mount(self) -> None:
        self._render_providers_view()

    def _render_providers_view(self) -> None:
        self.current_view = "providers"
        self.selected_provider_id = None
        self.query_one("#picker-title", Static).update("Select Model Provider (Tap provider to view models)")
        self.query_one("#picker-help", Static).update("Enter / Click: Open Provider  •  Esc: Cancel  •  ↑/↓: Navigate")
        ol = self.query_one("#picker-options", OptionList)
        ol.clear_options()

        idx = 0
        highlight_idx = 0
        for pid, pdata in self.provider_groups.items():
            icon = get_provider_icon_markup(pid)
            icon_str = f"{icon} " if icon and icon.strip() else ""
            name = pdata.get("name", pid)
            models = pdata.get("models", [])
            is_direct = pdata.get("direct_model", False)

            if is_direct:
                curr = " [bold green]CURRENT[/]" if self.current_model == pid else ""
                ol.add_option(Option(f"{icon_str}[bold cyan]{name}[/bold cyan]{curr}", id=f"direct:{pid}"))
            else:
                count_str = f"({len(models)} model{'s' if len(models) != 1 else ''})"
                curr = " [dim green]• contains active model[/dim green]" if any(m[0] == self.current_model for m in models) else ""
                ol.add_option(Option(f"{icon_str}[bold]{name:<22}[/bold] [#8b949e]{count_str}[/#8b949e]{curr}", id=f"prov:{pid}"))

            if any(m[0] == self.current_model for m in models) or (is_direct and self.current_model == pid):
                highlight_idx = idx
            idx += 1

        ol.highlighted = highlight_idx
        ol.focus()

    def _render_models_view(self, pid: str) -> None:
        self.current_view = "models"
        self.selected_provider_id = pid
        pdata = self.provider_groups.get(pid, {})
        pname = pdata.get("name", pid)
        icon = get_provider_icon_markup(pid)
        icon_str = f"{icon} " if icon and icon.strip() else ""

        self.query_one("#picker-title", Static).update(f"{icon_str}{pname} Models")
        self.query_one("#picker-help", Static).update("Enter / Click: Select Model  •  Esc: Back to Providers")

        ol = self.query_one("#picker-options", OptionList)
        ol.clear_options()
        ol.add_option(Option("[bold #58a6ff]← Back to Providers[/bold #58a6ff]", id="__back__"))

        models = pdata.get("models", [])
        highlight_idx = 1 if len(models) > 0 else 0
        for idx, (full_mid, display_label) in enumerate(models, start=1):
            m_icon = get_provider_icon_markup(full_mid) or icon
            m_icon_str = f"{m_icon} " if m_icon and m_icon.strip() else ""
            is_curr = (full_mid == self.current_model)
            curr_str = " [bold green]CURRENT[/]" if is_curr else ""
            ol.add_option(Option(f"{m_icon_str}{display_label}{curr_str}", id=f"model:{full_mid}"))
            if is_curr:
                highlight_idx = idx

        ol.highlighted = highlight_idx
        ol.focus()

    def action_handle_back_or_cancel(self) -> None:
        if self.current_view == "models":
            self._render_providers_view()
        else:
            self.dismiss(None)

    def action_select_current(self) -> None:
        ol = self.query_one("#picker-options", OptionList)
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            opt = ol.get_option_at_index(ol.highlighted)
            self._handle_choice(str(opt.id))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._handle_choice(str(event.option.id))

    def _handle_choice(self, choice_id: str) -> None:
        if choice_id == "__back__":
            self._render_providers_view()
            return
        # Placeholder row shown when every model of a provider was gated out by
        # the active mode. It is informational only.
        if choice_id.endswith("__none__"):
            return
        if choice_id.startswith("direct:"):
            self.dismiss(choice_id.replace("direct:", ""))
            return
        if choice_id.startswith("prov:"):
            pid = choice_id.replace("prov:", "")
            self._render_models_view(pid)
            return
        if choice_id.startswith("model:"):
            self.dismiss(choice_id.replace("model:", ""))
            return


class RecentModelsModal(ModalScreen[str | None]):
    """Upbox showing recent 5 models with their icons when the selected model in the prompt box is clicked."""

    DEFAULT_CSS = """
    RecentModelsModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.65);
    }

    #recent-models-card {
        width: 62;
        height: auto;
        max-height: 16;
        background: #0d1117;
        border: none;
        padding: 1 2;
    }

    #recent-models-title {
        color: #58a6ff;
        text-style: bold;
        text-align: center;
        padding: 0 0 1 0;
    }

    #recent-models-list {
        background: transparent;
        border: none;
        height: auto;
        max-height: 10;
    }

    #recent-models-list > .option-list--option {
        background: #161b22;
        padding: 0 2;
        margin-bottom: 1;
    }

    #recent-models-list > .option-list--option-highlighted {
        background: #21262d;
    }

    #recent-models-help {
        color: #8b949e;
        text-align: center;
        padding: 1 0 0 0;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("enter", "select_current", "Select"),
    ]

    def __init__(self, recent_models: list[str], current_model: str, theme_color: str = "#f97316"):
        super().__init__()
        self.recent_models = recent_models[:5]
        self.current_model = current_model
        self.theme_color = theme_color

    def compose(self) -> ComposeResult:
        with Container(id="recent-models-card"):
            yield Static("Recent Models", id="recent-models-title")
            ol = OptionList(id="recent-models-list")
            for m in self.recent_models:
                icon = get_provider_icon_markup(m)
                short_name = get_model_short_name(m)
                icon_prefix = f"{icon} " if icon and icon.strip() else ""
                curr_mark = " [bold green]CURRENT[/]" if m == self.current_model else ""
                ol.add_option(Option(f"{icon_prefix}[bold]{short_name}[/bold]{curr_mark}", id=m))
            yield ol
            yield Static("Click / Enter: Select  •  Esc: Close", id="recent-models-help")

    def on_mount(self) -> None:
        try:
            ol = self.query_one("#recent-models-list", OptionList)
            ol.focus()
        except Exception:
            pass

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_select_current(self) -> None:
        ol = self.query_one("#recent-models-list", OptionList)
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            opt = ol.get_option_at_index(ol.highlighted)
            self.dismiss(str(opt.id))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.id))


class ModePickerModal(ModalScreen[str | None]):
    """Toggle the task mode; each mode gates which models may be selected."""

    DEFAULT_CSS = """
    ModePickerModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.7);
    }

    #mode-picker-card {
        width: 74;
        height: auto;
        max-height: 22;
        background: #0d1117;
        border: none;
        padding: 1 2;
    }

    #mode-picker-title {
        color: #58a6ff;
        text-style: bold;
        text-align: center;
        padding: 0 0 1 0;
    }

    #mode-picker-list {
        background: transparent;
        border: none;
        height: auto;
        max-height: 12;
    }

    #mode-picker-list > .option-list--option {
        background: #161b22;
        padding: 0 1;
        margin-bottom: 1;
    }

    #mode-picker-list > .option-list--option-highlighted {
        background: #21262d;
    }

    #mode-picker-help {
        color: #6e7681;
        text-align: center;
        padding: 1 0 0 0;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("enter", "select_current", "Select"),
    ]

    def __init__(self, current_mode: str = DEFAULT_MODE):
        super().__init__()
        self.current_mode = normalize_mode(current_mode)

    def compose(self) -> ComposeResult:
        with Container(id="mode-picker-card"):
            yield Static("Task Mode", id="mode-picker-title")
            ol = OptionList(id="mode-picker-list")
            for mid in MODE_ORDER:
                info = MODES[mid]
                bench = info.get("bench")
                if mid == "build":
                    gate = " · any model · tagged by SWE/Pro score"
                elif bench:
                    gate = f" · needs {('SWE' if bench == 'swe' else 'Pro')} \u2265 {MODE_THRESHOLD:g}%"
                else:
                    gate = " · any model"
                curr = " [bold green]CURRENT[/]" if mid == self.current_mode else ""
                ol.add_option(
                    Option(
                        f"[bold]{info['label']}[/bold][dim] · {info['blurb']}{gate}[/dim]{curr}",
                        id=mid,
                    )
                )
            yield ol
            yield Static(
                "Enter / Click: switch mode  \u2022  Esc: close",
                id="mode-picker-help",
            )

    def on_mount(self) -> None:
        try:
            ol = self.query_one("#mode-picker-list", OptionList)
            idx = MODE_ORDER.index(self.current_mode) if self.current_mode in MODE_ORDER else 0
            ol.highlighted = idx
            ol.focus()
        except Exception:
            pass

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_select_current(self) -> None:
        ol = self.query_one("#mode-picker-list", OptionList)
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            self.dismiss(str(ol.get_option_at_index(ol.highlighted).id))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.id))


class TodoListModal(ModalScreen[None]):
    """Read-only view of the current Plan & Build task list."""

    DEFAULT_CSS = """
    TodoListModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.7);
    }

    #todo-list-card {
        width: 78;
        height: auto;
        max-height: 24;
        background: #0d1117;
        border: round #30363d;
        padding: 1 2;
    }

    #todo-list-title {
        color: #58a6ff;
        text-style: bold;
        text-align: center;
        padding: 0 0 1 0;
    }

    #todo-list-progress {
        color: #8b949e;
        text-align: center;
        padding: 0 0 1 0;
    }

    #todo-list-scroll {
        height: auto;
        max-height: 18;
    }

    .todo-list-row {
        height: auto;
        padding: 0;
    }

    #todo-list-help {
        color: #6e7681;
        text-align: center;
        padding: 1 0 0 0;
    }
    """

    BINDINGS = [("escape", "close", "Close")]

    def __init__(self, items: list[dict], phase: str = "", theme_color: str = "#f97316") -> None:
        super().__init__()
        self.items = list(items or [])
        self.phase = phase or ""
        self.theme_color = theme_color

    def compose(self) -> ComposeResult:
        import rich.markup

        done = sum(1 for item in self.items if item.get("status") == "done")
        total = len(self.items)
        circle = todo_store.progress_circle(done, total)
        label = phase_label(self.phase) or "Build"
        with Container(id="todo-list-card"):
            yield Static("Task List", id="todo-list-title")
            yield Static(
                f"{label} phase · {done}/{total} done {circle}",
                id="todo-list-progress",
            )
            with VerticalScroll(id="todo-list-scroll"):
                if not self.items:
                    yield Static(
                        "[#6e7681]No tasks yet. The model rewrites the list at the start of each phase.[/#6e7681]",
                        classes="todo-list-row",
                    )
                icons = {"done": "●", "in_progress": "◐", "pending": "○"}
                colors = {"done": "#3fb950", "in_progress": "#eab308", "pending": "#6e7681"}
                for index, item in enumerate(self.items, 1):
                    status = str(item.get("status") or "pending")
                    icon = icons.get(status, "○")
                    color = colors.get(status, "#6e7681")
                    text = rich.markup.escape(str(item.get("text") or ""))
                    yield Static(
                        f"[{color}]{icon}[/{color}] {index}. {text} [#6e7681]({status})[/#6e7681]",
                        classes="todo-list-row",
                    )
            yield Static("Esc / Click: close", id="todo-list-help")

    def action_close(self) -> None:
        self.dismiss(None)

    def on_click(self, event: events.Click) -> None:
        self.dismiss(None)


class SessionInputModal(ModalScreen[str | None]):
    """Small input modal dialog for renaming session or setting project dir."""

    DEFAULT_CSS = """
    SessionInputModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.7);
    }

    #session-input-card {
        width: 68;
        height: auto;
        background: #0d1117;
        border: none;
        padding: 1 2;
    }

    #session-input-title {
        color: #58a6ff;
        text-style: bold;
        text-align: center;
        margin-bottom: 1;
    }

    #session-input-field {
        background: #161b22;
        border: tall #30363d;
        color: #e6edf3;
        margin-bottom: 1;
    }

    #session-input-help {
        color: #8b949e;
        text-align: center;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
    ]

    def __init__(self, title: str, initial_value: str = "", placeholder: str = ""):
        super().__init__()
        self.modal_title = title
        self.initial_value = initial_value
        self.placeholder = placeholder

    def compose(self) -> ComposeResult:
        with Container(id="session-input-card"):
            yield Static(self.modal_title, id="session-input-title")
            yield Input(value=self.initial_value, placeholder=self.placeholder, id="session-input-field")
            yield Static("Enter: Confirm  •  Esc: Cancel", id="session-input-help")

    def on_mount(self) -> None:
        try:
            self.query_one("#session-input-field", Input).focus()
        except Exception:
            pass

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip())

    def action_cancel(self) -> None:
        self.dismiss(None)


class SessionActionChoiceModal(ModalScreen[str | None]):
    """Menu modal shown when a session block is selected: Open, Rename, Set Dir, Delete."""

    DEFAULT_CSS = """
    SessionActionChoiceModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.7);
    }

    #session-action-card {
        width: 60;
        height: auto;
        background: #161b22;
        border: none;
        padding: 1 2;
    }

    #session-action-title {
        color: #58a6ff;
        text-style: bold;
        text-align: center;
        margin-bottom: 0;
    }

    #session-action-sub {
        color: #8b949e;
        text-align: center;
        margin-bottom: 1;
    }

    #session-action-options {
        background: transparent;
        border: none;
        height: auto;
        max-height: 12;
    }

    #session-action-options > .option-list--option {
        background: #21262d;
        padding: 0 2;
        margin-bottom: 1;
    }

    #session-action-options > .option-list--option-highlighted {
        background: #30363d;
        color: #58a6ff;
    }

    #session-action-help {
        color: #8b949e;
        text-align: center;
        margin-top: 1;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("enter", "select_current", "Select"),
    ]

    def __init__(self, session_title: str):
        super().__init__()
        self.session_title = session_title

    def compose(self) -> ComposeResult:
        with Container(id="session-action-card"):
            yield Static("Session Actions", id="session-action-title")
            yield Static(f"Manage: {self.session_title}", id="session-action-sub")
            ol = OptionList(id="session-action-options")
            ol.add_option(Option("▶  Open Session (load messages & model)", id="open"))
            ol.add_option(Option("✎  Rename Session Title", id="rename"))
            ol.add_option(Option("📁  Set Attached Project Directory", id="set_dir"))
            ol.add_option(Option("📝  Edit Rules File (.phantombox/rules.md)", id="edit_rules"))
            ol.add_option(Option("[#f85149]✖[/#f85149]  Delete Session", id="delete"))
            yield ol
            yield Static("Enter / Click: Select  •  Esc: Back", id="session-action-help")

    def on_mount(self) -> None:
        try:
            self.query_one("#session-action-options", OptionList).focus()
        except Exception:
            pass

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_select_current(self) -> None:
        ol = self.query_one("#session-action-options", OptionList)
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            opt = ol.get_option_at_index(ol.highlighted)
            self.dismiss(str(opt.id))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.id))


class ConfirmModal(ModalScreen[bool]):
    """Generic confirmation dialog with custom title and message."""

    DEFAULT_CSS = """
    ConfirmModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.75);
    }

    #confirm-card {
        width: 54;
        height: auto;
        background: #161b22;
        border: none;
        padding: 1 2;
    }

    #confirm-title {
        color: #f97316;
        text-style: bold;
        text-align: center;
        margin-bottom: 1;
    }

    #confirm-msg {
        color: #e6edf3;
        text-align: center;
        margin-bottom: 1;
    }

    #confirm-buttons {
        align: center middle;
        height: auto;
    }

    #confirm-buttons Button {
        margin: 0 1;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("y", "confirm", "Confirm"),
        ("n", "cancel", "Cancel"),
    ]

    def __init__(self, title: str, message: str, confirm_text: str = "Yes", cancel_text: str = "No", variant: str = "primary"):
        super().__init__()
        self.modal_title = title
        self.modal_message = message
        self.confirm_text = confirm_text
        self.cancel_text = cancel_text
        self.variant = variant

    def compose(self) -> ComposeResult:
        with Container(id="confirm-card"):
            yield Static(self.modal_title, id="confirm-title")
            yield Static(self.modal_message, id="confirm-msg")
            with Horizontal(id="confirm-buttons"):
                yield Button(self.cancel_text, variant="default", id="btn-cancel")
                yield Button(self.confirm_text, variant=self.variant, id="btn-confirm")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-confirm":
            self.dismiss(True)
        else:
            self.dismiss(False)

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class ConfirmDeleteModal(ConfirmModal):
    """Clean confirmation dialog for deleting a session."""

    def __init__(self, session_title: str):
        super().__init__(
            title="Delete Session?",
            message=f"Are you sure you want to delete '{session_title}'?\nThis cannot be undone.",
            confirm_text="Delete",
            cancel_text="Cancel",
            variant="error"
        )


class RulesEditorModal(ModalScreen[str | None]):
    """Full-screen editor for .phantombox/rules.md file."""

    DEFAULT_CSS = """
    RulesEditorModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.9);
    }

    #rules-editor-panel {
        width: 90%;
        height: 85%;
        background: #0d1117;
        border: round #30363d;
        padding: 1 2;
    }

    #rules-editor-title {
        color: #58a6ff;
        text-style: bold;
        margin-bottom: 1;
    }

    #rules-editor-path {
        color: #8b949e;
        margin-bottom: 1;
    }

    #rules-editor-textarea {
        height: 1fr;
        background: #010409;
        border: tall #21262d;
        color: #e6edf3;
    }

    #rules-editor-help {
        color: #8b949e;
        text-align: center;
        margin-top: 1;
    }

    #rules-editor-buttons {
        height: auto;
        margin-top: 1;
        align: center middle;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Close"),
        ("ctrl+s", "save", "Save"),
    ]

    def __init__(self, file_path: str, initial_content: str):
        super().__init__()
        self.file_path = file_path
        self.initial_content = initial_content

    def compose(self) -> ComposeResult:
        with Container(id="rules-editor-panel"):
            yield Static("📝 Edit Project Rules", id="rules-editor-title")
            yield Static(f"File: {self.file_path}", id="rules-editor-path")
            from textual.widgets import TextArea
            ta = TextArea(self.initial_content, id="rules-editor-textarea", language="markdown")
            ta.show_line_numbers = True
            yield ta
            yield Static("Ctrl+S / Enter: Save  •  Esc: Cancel", id="rules-editor-help")

    def on_mount(self) -> None:
        try:
            self.query_one("#rules-editor-textarea", TextArea).focus()
        except Exception:
            pass

    def action_save(self) -> None:
        try:
            ta = self.query_one("#rules-editor-textarea", TextArea)
            self.dismiss(ta.text)
        except Exception:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class SessionsOverlayModal(ModalScreen[dict | None]):
    """Overlay modal showing horizontal blocks of sessions (title, date, tokens, model, dir)."""

    DEFAULT_CSS = """
    SessionsOverlayModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.85);
    }

    #sessions-card {
        width: 96;
        max-height: 28;
        background: #0d1117;
        border: none;
        padding: 1 2;
    }

    #sessions-card-title {
        color: #58a6ff;
        text-style: bold;
        text-align: center;
        margin-bottom: 0;
    }

    #sessions-card-subtitle {
        color: #8b949e;
        text-align: center;
        margin-bottom: 1;
    }

    #sessions-card-list {
        background: transparent;
        border: none;
        height: auto;
        max-height: 18;
    }

    #sessions-card-list > .option-list--option {
        background: #161b22;
        padding: 0 2;
        margin-bottom: 1;
    }

    #sessions-card-list > .option-list--option-highlighted {
        background: #21262d;
    }

    #sessions-card-help {
        color: #8b949e;
        text-align: center;
        margin-top: 1;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Close"),
        ("enter", "select_current", "Open/Actions"),
        ("r", "rename_current", "Rename"),
        ("p", "set_dir_current", "Set Dir"),
        ("d", "delete_current", "Delete"),
    ]

    def __init__(self, current_session_id: str = "", theme_color: str = "#f97316"):
        super().__init__()
        self.current_session_id = current_session_id
        self.theme_color = theme_color

    def compose(self) -> ComposeResult:
        with Container(id="sessions-card"):
            yield Static("Chat Sessions & Projects", id="sessions-card-title")
            yield Static("Select a session block to open or manage  •  Attached directories persist per session", id="sessions-card-subtitle")
            yield OptionList(id="sessions-card-list")
            yield Static("Enter/Click: Actions menu  •  \\[r] Rename  •  \\[p] Set Dir  •  \\[d] Delete  •  Esc: Close", id="sessions-card-help")

    def on_mount(self) -> None:
        self._refresh_list()

    def _refresh_list(self) -> None:
        ol = self.query_one("#sessions-card-list", OptionList)
        ol.clear_options()
        sessions = list_saved_sessions()

        if not sessions:
            ol.add_option(Option("[dim]No saved sessions yet. Start chatting or click '+ New session'[/dim]", id="__empty__"))
            return

        highlight_idx = 0
        for idx, s in enumerate(sessions):
            sid = s.get("id")
            title = s.get("title") or s.get("name") or "Untitled Session"
            created_ts = s.get("created_at") or s.get("timestamp") or time.time()
            try:
                dt_str = datetime.datetime.fromtimestamp(created_ts).strftime("%b %d, %Y %I:%M %p")
            except Exception:
                dt_str = "recent"
            tokens = s.get("token_count", 0)
            m_name = s.get("model", "unknown")
            p_dir_full = s.get("project_dir", "")
            if p_dir_full:
                # Show full path, truncate if too long
                p_path = Path(p_dir_full)
                if len(str(p_path)) > 50:
                    parts = p_path.parts
                    if len(parts) >= 2:
                        p_dir = str(Path(*parts[-2:]))
                    else:
                        p_dir = p_path.name
                else:
                    p_dir = str(p_path)
            else:
                p_dir = "DefaultProject"
            is_active = (sid == self.current_session_id)
            active_badge = " [bold green]ACTIVE[/bold green]" if is_active else ""

            card_markup = (
                f"[bold #e6edf3]{title}[/bold #e6edf3]{active_badge}   [#58a6ff]{tokens:,} tokens[/#58a6ff]\n"
                f"[dim]Created: {dt_str}  •  Model: {m_name}  •  Dir: {p_dir}[/dim]"
            )
            ol.add_option(Option(card_markup, id=sid))
            if is_active:
                highlight_idx = idx

        ol.highlighted = highlight_idx
        ol.focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_select_current(self) -> None:
        ol = self.query_one("#sessions-card-list", OptionList)
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            opt = ol.get_option_at_index(ol.highlighted)
            sid = str(opt.id)
            if sid != "__empty__":
                self._open_session_actions(sid)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        sid = str(event.option.id)
        if sid != "__empty__":
            self._open_session_actions(sid)

    def _open_session_actions(self, sid: str) -> None:
        s_data = load_chat_session(sid)
        cur_title = s_data.get("title", "") if s_data else "Session"

        def on_action(choice: str | None) -> None:
            if not choice:
                return
            if choice == "open":
                self.dismiss({"action": "load", "session_id": sid})
            elif choice == "rename":
                self._do_rename(sid)
            elif choice == "set_dir":
                self._do_set_dir(sid)
            elif choice == "edit_rules":
                self._do_edit_rules(sid)
            elif choice == "delete":
                self._do_delete(sid)

        self.app.push_screen(SessionActionChoiceModal(cur_title), on_action)

    def _do_rename(self, sid: str) -> None:
        s_data = load_chat_session(sid)
        cur_title = s_data.get("title", "") if s_data else ""

        def on_renamed(new_title: str | None) -> None:
            if new_title:
                rename_session(sid, new_title)
                self._refresh_list()
                self.app.notify(f"Renamed session to '{new_title}'.", title="Session Renamed")

        self.app.push_screen(SessionInputModal("Rename Session Title", initial_value=cur_title), on_renamed)

    def _do_set_dir(self, sid: str) -> None:
        s_data = load_chat_session(sid)
        cur_dir = s_data.get("project_dir", "") if s_data else ""

        def on_dir_set(new_dir: str | None) -> None:
            if not new_dir:
                return
            
            # Validate the directory path
            from pathlib import Path
            try:
                path_obj = Path(new_dir).expanduser()
                
                # Check for obviously invalid paths (like /hello/ on Windows, or non-existent parent)
                if path_obj.is_absolute():
                    # On Windows, drive letter must exist
                    import os
                    if os.name == 'nt':
                        drive = path_obj.drive
                        if drive and not os.path.exists(drive + os.sep):
                            self.app.notify(f"Invalid drive: {drive}", title="Invalid Path", severity="error")
                            return
                
                # Check if path exists
                if path_obj.exists():
                    # Path exists - use it
                    set_session_project_dir(sid, str(path_obj))
                    self._refresh_list()
                    self.app.notify(f"Project directory set to '{path_obj}'.", title="Project Directory")
                else:
                    # Path doesn't exist - ask to create
                    def on_confirm_create(confirmed: bool) -> None:
                        if confirmed:
                            try:
                                path_obj.mkdir(parents=True, exist_ok=True)
                                set_session_project_dir(sid, str(path_obj))
                                self._refresh_list()
                                self.app.notify(f"Created and set project directory to '{path_obj}'.", title="Project Directory")
                            except Exception as e:
                                self.app.notify(f"Failed to create directory: {e}", title="Error", severity="error")
                    
                    self.app.push_screen(
                        ConfirmDeleteModal(
                            f"Directory '{new_dir}' does not exist.\nCreate it?"
                        ),
                        on_confirm_create
                    )
                    
            except Exception as e:
                self.app.notify(f"Invalid path: {e}", title="Invalid Path", severity="error")

        self.app.push_screen(SessionInputModal("Set Attached Project Directory", initial_value=cur_dir, placeholder="C:/path/to/project"), on_dir_set)

    def _do_delete(self, sid: str) -> None:
        s_data = load_chat_session(sid)
        cur_title = s_data.get("title", "") if s_data else "Session"

        def on_confirmed(confirmed: bool | None) -> None:
            if not confirmed:
                return
            delete_chat_session(sid)
            self.app.notify(
                f"Deleted '{cur_title}'. It will not come back on the next save.",
                title="Session Deleted",
            )
            if sid == self.current_session_id:
                # Deleting the session you are chatting in also closes it, so
                # the active chat is replaced by a fresh one instead of
                # autosaving the deleted id back into the database.
                self.dismiss({"action": "deleted_current", "session_id": sid})
                return
            self._refresh_list()

        self.app.push_screen(ConfirmDeleteModal(cur_title), on_confirmed)

    def _do_edit_rules(self, sid: str) -> None:
        """Open the project rules file for editing."""
        s_data = load_chat_session(sid)
        proj_dir = s_data.get("project_dir", "") if s_data else ""
        
        if not proj_dir:
            self.app.notify("No project directory attached to this session.", title="Edit Rules", severity="warning")
            return
        
        from phantombox.rules import rules_file_path
        rules_path = rules_file_path(proj_dir)
        
        if not rules_path:
            self.app.notify("Could not determine rules file path.", title="Edit Rules", severity="error")
            return
        
        # Read existing rules or create default
        try:
            content = rules_path.read_text(encoding="utf-8") if rules_path.exists() else ""
        except Exception:
            content = ""
        
        def on_saved(new_content: str | None) -> None:
            if new_content is None:
                return
            try:
                rules_path.parent.mkdir(parents=True, exist_ok=True)
                rules_path.write_text(new_content.strip() + "\n", encoding="utf-8")
                self.app.notify(f"Rules saved to {rules_path}", title="Rules Updated", severity="information")
            except Exception as e:
                self.app.notify(f"Failed to save rules: {e}", title="Error", severity="error")
        
        # Use a full-screen editor modal for the rules file
        from phantombox.chat import RulesEditorModal
        self.app.push_screen(RulesEditorModal(str(rules_path), content), on_saved)

    def action_rename_current(self) -> None:
        ol = self.query_one("#sessions-card-list", OptionList)
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            opt = ol.get_option_at_index(ol.highlighted)
            sid = str(opt.id)
            if sid != "__empty__":
                self._do_rename(sid)

    def action_set_dir_current(self) -> None:
        ol = self.query_one("#sessions-card-list", OptionList)
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            opt = ol.get_option_at_index(ol.highlighted)
            sid = str(opt.id)
            if sid != "__empty__":
                self._do_set_dir(sid)

    def action_delete_current(self) -> None:
        ol = self.query_one("#sessions-card-list", OptionList)
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            opt = ol.get_option_at_index(ol.highlighted)
            sid = str(opt.id)
            if sid != "__empty__":
                self._do_delete(sid)


class ApiKeyInputModal(ModalScreen[bool]):
    """Modal dialog to enter, save, or clear an API key for an external provider."""

    DEFAULT_CSS = """
    ApiKeyInputModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.85);
    }

    #apikey-container {
        width: 76;
        height: auto;
        background: #0d1117;
        border: none;
        padding: 1 2;
    }

    #apikey-title {
        color: #58a6ff;
        text-style: bold;
        text-align: center;
        margin-bottom: 0;
    }

    #apikey-desc {
        color: #8b949e;
        text-align: center;
        margin-bottom: 1;
    }

    #apikey-status {
        text-align: center;
        margin-bottom: 1;
    }

    #apikey-input {
        background: #161b22;
        border: tall #30363d;
        margin-bottom: 1;
    }

    #apikey-buttons {
        align: center middle;
        height: auto;
        margin-top: 0;
        margin-bottom: 1;
    }

    #apikey-buttons Button {
        margin: 0 1;
    }

    #apikey-help {
        color: #8b949e;
        text-align: center;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
    ]

    def __init__(self, provider_id: str, theme_color: str = "#f97316"):
        super().__init__()
        self.provider_id = provider_id
        self.theme_color = theme_color
        self.p_info = get_provider(provider_id) or {"name": provider_id, "description": ""}

    def compose(self) -> ComposeResult:
        p_name = self.p_info.get("name", self.provider_id)
        desc = self.p_info.get("description", "")
        current_key = get_provider_key(self.provider_id)

        if current_key:
            masked = current_key[:4] + "••••" + current_key[-4:] if len(current_key) > 8 else "••••••••"
            status_text = f"[bold green]Connected[/bold green] (Key: {masked})"
        else:
            status_text = "[dim yellow]Not connected[/dim yellow]"

        with Container(id="apikey-container"):
            yield Static(f"Connect Provider: {p_name}", id="apikey-title")
            if desc:
                yield Static(desc, id="apikey-desc")
            yield Static(status_text, id="apikey-status")
            yield Input(
                placeholder=f"Enter {p_name} API Key...",
                id="apikey-input",
                password=True,
            )
            with Horizontal(id="apikey-buttons"):
                yield Button("Save Key", id="btn-save", variant="primary")
                if current_key:
                    yield Button("Disconnect", id="btn-disconnect", variant="error")
                yield Button("Cancel", id="btn-cancel")
            yield Static("Enter: Save  •  Esc: Cancel", id="apikey-help")

    def on_mount(self) -> None:
        self.query_one("#apikey-input", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._save_and_dismiss()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-save":
            self._save_and_dismiss()
        elif btn_id == "btn-disconnect":
            set_provider_key(self.provider_id, "")
            self.dismiss(True)
        elif btn_id == "btn-cancel":
            self.dismiss(False)

    def _save_and_dismiss(self) -> None:
        inp = self.query_one("#apikey-input", Input)
        val = inp.value.strip()
        if val:
            set_provider_key(self.provider_id, val)
            self.dismiss(True)
        else:
            self.dismiss(False)


class ProvidersConnectModal(ModalScreen[None]):
    """Modal screen for connecting external Cloud LLM providers (OpenRouter, Groq, Claude, OpenAI, etc.)."""

    DEFAULT_CSS = """
    ProvidersConnectModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.8);
    }

    #providers-container {
        width: 88;
        max-height: 28;
        background: #0d1117;
        border: none;
        padding: 1 2;
    }

    #providers-title {
        color: #58a6ff;
        text-style: bold;
        text-align: center;
        margin-bottom: 0;
    }

    #providers-info {
        color: #8b949e;
        text-align: center;
        margin-bottom: 1;
    }

    #providers-options {
        background: transparent;
        border: none;
        height: auto;
        max-height: 18;
    }

    #providers-options > .option-list--option {
        background: #161b22;
        padding: 0 2;
        margin-bottom: 1;
    }

    #providers-options > .option-list--option-highlighted {
        background: #21262d;
    }

    #providers-help {
        color: #8b949e;
        text-align: center;
        margin-top: 1;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("enter", "select_current", "Select"),
    ]

    def __init__(self, theme_color: str = "#f97316"):
        super().__init__()
        self.theme_color = theme_color

    def compose(self) -> ComposeResult:
        with Container(id="providers-container"):
            yield Static("External Cloud Model Providers", id="providers-title")
            yield Static("Connect API keys to use cloud models in Phantombox chat & /models", id="providers-info")
            yield OptionList(id="providers-options")
            yield Static("Enter: Connect / Edit Key  •  Esc: Close  •  ↑/↓: Navigate", id="providers-help")

    def on_mount(self) -> None:
        self._refresh_options()

    def _refresh_options(self) -> None:
        ol = self.query_one("#providers-options", OptionList)
        highlighted_id = None
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            try:
                highlighted_id = ol.get_option_at_index(ol.highlighted).id
            except Exception:
                pass

        ol.clear_options()
        all_providers = get_all_providers()

        for p in all_providers:
            pid = p["id"]
            icon = get_provider_icon_markup(pid)
            icon_str = f"{icon} " if icon and icon.strip() else ""
            connected = is_provider_connected(pid)
            dot = "●" if connected else "○"
            status_tag = "[bold green]CONNECTED[/]    " if connected else "[dim]NOT CONNECTED[/dim]"
            label = f"{icon_str}{dot} {status_tag} {p['name']:<18} ({p['description']})"
            ol.add_option(Option(label, id=f"provider_{pid}"))

        if highlighted_id:
            for idx in range(ol.option_count):
                if ol.get_option_at_index(idx).id == highlighted_id:
                    ol.highlighted = idx
                    break
        ol.focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_select_current(self) -> None:
        ol = self.query_one("#providers-options", OptionList)
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            opt = ol.get_option_at_index(ol.highlighted)
            self._handle_provider_select(str(opt.id))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        opt_id = str(event.option.id or event.option_id)
        self._handle_provider_select(opt_id)

    def _handle_provider_select(self, opt_id: str) -> None:
        if opt_id.startswith("provider_"):
            provider_id = opt_id.replace("provider_", "")
            p_spec = get_provider(provider_id)
            if p_spec and p_spec.get("no_key_required"):
                # No API key required for phantombox router
                self.app.notify("PhantomBox Smart Router is enabled by default. Select 'phantombox/router' in /models.", title="PhantomBox Router")
                return

            def on_key_modal_closed(changed: bool) -> None:
                self._refresh_options()
                if is_provider_connected(provider_id):
                    asyncio.create_task(fetch_provider_models(provider_id))

            self.app.push_screen(ApiKeyInputModal(provider_id, theme_color=self.theme_color), on_key_modal_closed)


class SettingsModal(ModalScreen[None]):
    """Modal screen for configuring permission levels and path scopes."""

    DEFAULT_CSS = """
    SettingsModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.8);
    }

    #settings-container {
        width: 86;
        max-height: 32;
        background: #0d1117;
        border: none;
        padding: 1 2;
    }

    #settings-title {
        color: #58a6ff;
        text-style: bold;
        text-align: center;
        margin-bottom: 0;
    }

    #settings-ws-info {
        color: #8b949e;
        text-align: center;
        margin-bottom: 1;
    }

    #settings-options {
        background: transparent;
        border: none;
        height: auto;
        max-height: 20;
    }

    #settings-options > .option-list--option {
        background: #161b22;
        padding: 0 2;
        margin-bottom: 1;
    }

    #settings-options > .option-list--option-highlighted {
        background: #21262d;
    }

    #settings-help {
        color: #8b949e;
        text-align: center;
        margin-top: 1;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("enter", "select_current", "Select"),
    ]

    def __init__(self, theme_color: str = "#f97316"):
        super().__init__()
        self.theme_color = theme_color

    def compose(self) -> ComposeResult:
        ws_path = str(get_workspace_dir())
        with Container(id="settings-container"):
            yield Static("Settings: Tools & Permissions", id="settings-title")
            yield Static(f"AI Workspace: {ws_path}", id="settings-ws-info")
            yield OptionList(id="settings-options")
            yield Static("Enter: Toggle / Select  •  Esc: Save & Close", id="settings-help")

    def on_mount(self) -> None:
        self._refresh_options()
        self._refresh_options()

    def _refresh_options(self) -> None:
        cfg = load_config()
        mode = cfg.get("permission_mode", "restricted")
        reads = cfg.get("allowed_read_paths", ["*"])
        writes = cfg.get("allowed_write_paths", ["*"])
        custom_auto = cfg.get("custom_auto_approve_tools", ["list_dir", "read_file", "create_file", "create_folder", "internet_search"])
        online_search = cfg.get("enable_internet_search", True)

        ol = self.query_one("#settings-options", OptionList)
        highlighted_id = None
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            try:
                highlighted_id = ol.get_option_at_index(ol.highlighted).id
            except Exception:
                pass

        ol.clear_options()

        # Modes
        r_tag = "[bold green]ACTIVE[/]  " if mode == "restricted" else "        "
        c_tag = "[bold green]ACTIVE[/]  " if mode == "custom" else "        "
        f_tag = "[bold green]ACTIVE[/]  " if mode == "full_access" else "        "

        ol.add_option(Option(f"{r_tag}Mode: Restricted (Every tool run requires confirmation)", id="mode_restricted"))
        ol.add_option(Option(f"{c_tag}Mode: Custom Config (Configure per-tool auto-approval)", id="mode_custom"))
        ol.add_option(Option(f"{f_tag}Mode: Full Access (All tools run without confirmation)", id="mode_full_access"))

        # Scopes within phantombox-dir
        read_scope_str = "All files (*)" if "*" in reads else ", ".join(reads)
        write_scope_str = "All files (*)" if "*" in writes else ", ".join(writes)
        ol.add_option(Option(f"  • Read Scope (in phantombox-dir): {read_scope_str} (Enter to toggle)", id="toggle_read"))
        ol.add_option(Option(f"  • Write Scope (in phantombox-dir): {write_scope_str} (Enter to toggle)", id="toggle_write"))

        # Internet search toggle
        search_status = "[bold green]ENABLED[/]" if online_search else "[bold red]DISABLED[/]"
        ol.add_option(Option(f"  • Online Internet Search: {search_status} (Enter to toggle)", id="toggle_search"))

        # Thinking / Deep reasoning toggle
        thinking_enabled = cfg.get("enable_thinking", False)
        thinking_status = "[bold green]ENABLED[/]" if thinking_enabled else "[bold red]DISABLED[/]"
        ol.add_option(Option(f"  • Thinking / Deep Reasoning: {thinking_status} (Enter to toggle)", id="toggle_thinking"))

        # Custom tool permissions
        if mode == "custom":
            all_tools = ["list_dir", "read_file", "create_file", "create_folder", "write_file", "edit_file", "move_file", "delete_file", "internet_search", "run_command", "call_subagent"]
            for tool_name in all_tools:
                is_auto = tool_name in custom_auto
                status = "[bold cyan]AUTO-RUN[/]" if is_auto else "[bold yellow]ASK CONFIRMATION[/]"
                ol.add_option(Option(f"    - Tool '{tool_name}': {status}", id=f"tool_{tool_name}"))

        # Restore highlight
        if highlighted_id:
            for idx in range(ol.option_count):
                if ol.get_option_at_index(idx).id == highlighted_id:
                    ol.highlighted = idx
                    break
        ol.focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_select_current(self) -> None:
        ol = self.query_one("#settings-options", OptionList)
        if ol.highlighted is not None and ol.highlighted < ol.option_count:
            opt = ol.get_option_at_index(ol.highlighted)
            self._apply_option_toggle(str(opt.id))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        opt_id = str(event.option.id or event.option_id)
        self._apply_option_toggle(opt_id)

    def _apply_option_toggle(self, opt_id: str) -> None:
        cfg = load_config()

        if opt_id == "mode_restricted":
            set_config_val("permission_mode", "restricted")
        elif opt_id == "mode_custom":
            set_config_val("permission_mode", "custom")
        elif opt_id == "mode_full_access":
            set_config_val("permission_mode", "full_access")
        elif opt_id == "toggle_read":
            reads = cfg.get("allowed_read_paths", ["*"])
            set_config_val("allowed_read_paths", ["."] if "*" in reads else ["*"])
        elif opt_id == "toggle_write":
            writes = cfg.get("allowed_write_paths", ["*"])
            set_config_val("allowed_write_paths", ["."] if "*" in writes else ["*"])
        elif opt_id == "toggle_search":
            cur_search = cfg.get("enable_internet_search", True)
            set_config_val("enable_internet_search", not cur_search)
        elif opt_id == "toggle_thinking":
            cur_thinking = cfg.get("enable_thinking", False)
            set_config_val("enable_thinking", not cur_thinking)
        elif opt_id.startswith("tool_"):
            tool_name = opt_id.replace("tool_", "")
            custom_auto = list(cfg.get("custom_auto_approve_tools", []))
            if tool_name in custom_auto:
                custom_auto.remove(tool_name)
            else:
                custom_auto.append(tool_name)
            set_config_val("custom_auto_approve_tools", custom_auto)

        self._refresh_options()


def format_assistant_markdown(text: str) -> str:
    """Format assistant reply, styling  thinking...</think> reasoning blocks cleanly."""
    if " thinking" not in text:
        return text

    if "</think>" in text:
        parts = text.split("</think>", 1)
        think_part = parts[0].replace(" thinking", "").strip()
        answer_part = parts[1].strip()
        if think_part:
            lines = [f"> *{line}*" if line.strip() else ">" for line in think_part.splitlines()]
            think_formatted = "**Thought Process:**\n" + "\n".join(lines)
            if answer_part:
                return f"{think_formatted}\n\n---\n\n{answer_part}"
            return think_formatted
        return answer_part
    else:
        # Currently in active thinking stream
        think_part = text.replace(" thinking", "").strip()
        lines = [f"> *{line}*" if line.strip() else ">" for line in think_part.splitlines()]
        return "**Thinking...**\n" + "\n".join(lines)


_TOOLS_UNAVAILABLE_NOTE = (
    "TOOLS UNAVAILABLE THIS TURN: the selected model cannot call tools. "
    "Do not write tool-call syntax, JSON tool calls or `<tool_call>` blocks, and do "
    "not pretend to read files, run commands or search. Answer in prose and state "
    "plainly what you cannot inspect."
)


def _looks_like_tool_payload_error(exc: Exception) -> bool:
    """True when an API error likely means the endpoint rejected tool schemas."""
    message = str(exc).lower()
    mentions_tools = "tool" in message or "function" in message
    rejected = any(
        token in message
        for token in ("400", "422", "invalid", "unsupported", "not supported", "bad request")
    )
    return mentions_tools and rejected


class SuggestionChip(Static):
    """Rounded, coloured starter-prompt chip shown on the welcome screen.

    Clicking one (or tabbing to it and pressing Enter) submits its prompt, which
    is the behaviour users expect from modern chat landing pages.
    """

    can_focus = True

    class Selected(Message):
        def __init__(self, prompt: str) -> None:
            super().__init__()
            self.prompt = prompt

    def __init__(self, label: str, prompt: str, color: str, **kwargs) -> None:
        # Short, single-line display label. The chip is deliberately narrow, so the
        # full text lives in the tooltip and in `prompt` — showing 30+ chars here
        # made every card truncate to a fragment ("Explain this", "Write a").
        super().__init__(label, **kwargs)
        self.prompt = prompt
        self.chip_color = color
        self.tooltip = prompt
        self.styles.border = ("round", color)
        self.styles.color = color

    def on_click(self) -> None:
        self.post_message(self.Selected(self.prompt))

    def on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.stop()
            self.post_message(self.Selected(self.prompt))

    def on_focus(self) -> None:
        self.styles.text_style = "bold"

    def on_blur(self) -> None:
        self.styles.text_style = "none"


# -------------------------------------------------------------------------
# Colorful tool-action cards + diff side-viewer
# -------------------------------------------------------------------------

def build_diff_rich(diff_entries: list, max_lines: int | None = None) -> str:
    """Render the structured diff from phantombox.tools as rich markup.

    Green `+` lines, red `−` lines, dim context lines. Optional line cap for
    the inline preview (the full diff lives in the side viewer).
    """
    lines = []
    shown = 0
    for e in diff_entries:
        t = e.get("type")
        text = (e.get("line") or "").rstrip("\n")
        if t == "add":
            lines.append(f"[on #0f2417]  [#3fb950 bold]+[/#3fb950 bold] {text}[/on #0f2417]")
        elif t == "del":
            lines.append(f"[on #2d1214]  [#f85149 bold]−[/#f85149 bold] {text}[/on #2d1214]")
        else:
            lines.append(f"  [#6e7681]  {text}[/#6e7681]")
        shown += 1
        if max_lines is not None and shown >= max_lines:
            remaining = len(diff_entries) - shown
            if remaining > 0:
                lines.append(f"[#8b949e]  … {remaining} more line(s)[/#8b949e]")
            break
    return "\n".join(lines) if lines else "[#6e7681](no textual changes)[/#6e7681]"


class ToolActionCard(Container):
    """Collapsible step card for one tool action the model took.

    The header is one compact step row (e.g. "Edited file · app.py" or
    "Used Shell · npm test") with a toggle arrow. Expanding shows the diff
    (for file ops) or the command (for shell) inline — no side panel, no
    result dump. Clean and minimal.
    """

    can_focus = False

    def __init__(self, title: str, body_rich: str, kind: str = "tool", action: dict | None = None) -> None:
        super().__init__(classes=f"tool-card tool-card-{kind}")
        self.card_title = title
        self.body_rich = body_rich
        self.kind = kind
        self.action = action or {}
        self.expanded = False

    def compose(self) -> ComposeResult:
        with Horizontal(classes="tool-card-head"):
            yield Static("▸", classes="tool-card-arrow")
            yield Static(self.card_title, classes="tool-card-title", markup=True)
        body = Static(self.body_rich, classes="tool-card-body", markup=True)
        body.display = False
        yield body

    def _toggle(self) -> None:
        self.expanded = not self.expanded
        try:
            self.query_one(".tool-card-arrow", Static).update("▾" if self.expanded else "▸")
            self.query_one(".tool-card-body", Static).display = self.expanded
        except Exception:
            pass

    def on_click(self, event: events.Click) -> None:
        self._toggle()
        event.stop()


class ChatMessage(Container):
    """A chat message widget supporting user, assistant, system, and tool roles.

    Assistant bodies are rendered as Markdown, so callers must never pass Rich
    markup (e.g. ``[dim]...[/dim]``) as assistant content: it would appear
    literally in the chat. System bodies are the only ones that accept markup.
    """

    def __init__(
        self,
        sender_name: str,
        content: str,
        role: str,
        sender_color: str = "",
    ) -> None:
        super().__init__(classes=f"message-row role-{role}")
        self.sender_name = sender_name
        self.content = content
        self.role = role
        self.sender_color = sender_color

    def compose(self) -> ComposeResult:
        header = Static(f"● {self.sender_name}", classes="message-header")
        if self.sender_color:
            header.styles.color = self.sender_color
        yield header
        if self.role == "assistant":
            yield Static(Markdown(format_assistant_markdown(self.content)), classes="message-body")
            yield Static("", classes="message-imprint", id="message-imprint-line")
        elif self.role == "system":
            from rich.text import Text
            try:
                body_renderable = Text.from_markup(self.content)
            except Exception:
                body_renderable = Text(self.content)
            yield Static(body_renderable, classes="message-body")
        else:
            from rich.text import Text
            yield Static(Text(self.content), classes="message-body")

    def update_content(self, new_content: str) -> None:
        self.content = new_content
        body = self.query_one(".message-body", Static)
        if self.role == "assistant":
            # Check if router imprint is present at end of message
            # e.g.: --- \n *Response returned by: **model** via **phantombox** after 1.2s*
            imprint_marker = "\n\n---\n*Response returned by: "
            if imprint_marker in new_content:
                main_text, imprint_text = new_content.split(imprint_marker, 1)
                body.update(Markdown(format_assistant_markdown(main_text)))

                try:
                    imprint_line = self.query_one("#message-imprint-line", Static)
                    # Parse model, provider/subagent tag, and latency
                    # Example imprint_text: "**groq/llama-3.3-70b** via **phantombox** (subagent1) after 1.2s*"
                    clean_imp = imprint_text.rstrip("*").strip()
                    parts = clean_imp.split(" via ")
                    model_part = parts[0].replace("**", "").strip() if parts else ""
                    rest = parts[1] if len(parts) > 1 else ""

                    via_part = "phantombox"
                    sub_part = ""
                    time_part = ""
                    if " after " in rest:
                        after_split = rest.split(" after ")
                        time_part = after_split[1].replace("*", "").strip()
                        mid = after_split[0]
                    else:
                        mid = rest

                    if "(subagent1)" in mid:
                        sub_part = " [bold cyan](subagent1)[/bold cyan]"

                    colored_footer = (
                        f"[dim]───[/dim]\n"
                        f"[dim]Response returned by:[/dim] [bold cyan]{model_part}[/bold cyan] "
                        f"[dim]via[/dim] [bold #f97316]{via_part}[/bold #f97316]{sub_part} "
                        f"[dim]after[/dim] [bold green]{time_part}[/bold green]"
                    )
                    imprint_line.update(colored_footer)
                    imprint_line.styles.display = "block"
                except Exception:
                    pass
            else:
                body.update(Markdown(format_assistant_markdown(new_content)))
        else:
            from rich.text import Text
            if self.role == "system":
                try:
                    body.update(Text.from_markup(new_content))
                except Exception:
                    body.update(Text(new_content))
            else:
                body.update(Text(new_content))


class ChatLog(VerticalScroll):
    """Plain chronological conversation log.

    Messages are appended oldest-first and scroll in normal container flow.
    There is deliberately no pinning, offsetting or re-sizing of user messages
    here: a message is drawn exactly where it was appended, in live chat and in
    loaded history alike.
    """


class SuggestionsRow(Container):
    """Interactive selectable suggestions rendered from subagent."""

    class Selected(Message):
        def __init__(self, suggestion_text: str) -> None:
            super().__init__()
            self.suggestion_text = suggestion_text

    def __init__(self, agent_name: str, suggestions: list[str]) -> None:
        super().__init__(classes="suggestions-row")
        self.agent_name = agent_name
        self.suggestions = suggestions

    def compose(self) -> ComposeResult:
        yield Static(f"💡 Subagent ({self.agent_name}) Suggestions (Click or Enter to send):", classes="suggestions-header")
        ol = OptionList(classes="suggestions-options")
        for idx, s in enumerate(self.suggestions):
            clean_s = s.strip().lstrip("•-*0123456789. \t").strip()
            low_s = clean_s.lower()
            if not clean_s or len(clean_s) < 2:
                continue
            # Double check against any provider / router imprint text
            if "response returned by" in low_s or "returned by:" in low_s or "via phantombox" in low_s:
                continue
            if "notice: all cloud" in low_s or "router alert" in low_s:
                continue
            ol.add_option(Option(f"  ➜ {clean_s}", id=clean_s))
        yield ol

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        chosen_text = str(event.option.id or event.option_id)
        self.post_message(self.Selected(chosen_text))


class HeroLogo(Static):
    """Small, filled, shadowed "phantombox.ai" wordmark for the welcome screen.

    A single static render -- no animation, no timer. Re-coloured via
    ``set_color`` when the user runs /color.
    """

    def __init__(self, color: str = "#f97316", **kwargs) -> None:
        kwargs.setdefault("markup", False)
        rows = branding.logo_frames()[0]
        super().__init__("\n".join(rows), **kwargs)
        self.logo_color = color

    def on_mount(self) -> None:
        self.styles.color = self.logo_color

    def set_color(self, color: str) -> None:
        self.logo_color = color
        try:
            self.styles.color = color
        except Exception:
            pass

    def show_animation(self) -> None:
        """No-op: the wordmark is static now (kept for _apply_hero)."""
        pass

    def show_plain(self) -> None:
        """Fallback for terminals without block glyphs."""
        self.update("\n".join(branding.logo_plain_rows()))

    def stop(self) -> None:
        """No-op: nothing animates."""
        pass


class PhantomChat(App):
    """Main chat application styled after OpenCode."""

    CSS = """
    Screen {
        background: #0d1117;
        color: #e6edf3;
        scrollbar-size-vertical: 0;
        scrollbar-size-horizontal: 0;
    }

    * {
        scrollbar-size-vertical: 0;
        scrollbar-size-horizontal: 0;
    }

    VerticalScroll {
        scrollbar-size-vertical: 0;
        scrollbar-size-horizontal: 0;
    }

    /* =========================================================================
       Welcome Screen (Hero ASCII Banner + Centered Prompt Box)
       ========================================================================= */
    #welcome-container {
        width: 100%;
        height: 1fr;
        align: center middle;
    }

    #welcome-wrapper {
        width: 90;
        height: auto;
        align: center middle;
    }

    # Hero row: the animated wordmark gets room above it (a widget that starts
    # exactly at y=0 loses its top line to the container edge).
    #hero-row {
        width: 100%;
        height: auto;
        align: center middle;
        margin-bottom: 1;
        padding-top: 2;
    }

    # Hero: the animated wordmark (logo.txt) sits centred on its own row.
    # Hero row: the animated wordmark gets room above it (a widget that starts
    # exactly at y=0 loses its top line to the container edge) and the grid below
    # is sized so the whole block stays vertically centred.
    #hero-row {
        width: 100%;
        height: auto;
        align: center middle;
        margin-bottom: 1;
        padding-top: 2;
    }

    #hero-banner {
        width: auto;
        height: auto;
        content-align: center middle;
        text-align: center;
        color: #f97316;
        padding: 0 1;
    }

    /* ---------------------------------------------------------------------
       Prompt card (both welcome + dock variants)

       Requirements this implements:
         * the card background stays dark; the *border* carries the /color
           accent, together with the selected-model tag inside the footer
         * taller box -> PromptArea starts at 4 rows and flexes upward
         * the *same* look is kept once chat starts (dock card mirrors these)
       --------------------------------------------------------------------- */
    #welcome-prompt-card, #dock-prompt-card {
       width: 100%;
       height: auto;
       background: #0d1117;
       border: round #f97316;
       padding: 0;
    }

    #welcome-prompt-card:focus-within, #dock-prompt-card:focus-within {
       background: #0d1117;
       border: round #f97316;
    }

    /* Inner input layer: 1 cell inside the border, same dark colour, so the
       border reads as a ring around the dark box. */
    #welcome-prompt-card PromptArea, #dock-prompt-card PromptArea {
       width: 100%;
       /* Taller box: 5 content rows (was 3 originally, 4 in the last pass).
           The widget grows from here as the user types (see
           PromptArea._height_for_lines). */
       height: 5;
       min-height: 5;
       background: #0d1117;
       border: none;
       margin: 0 1 1 1;
       color: #e6edf3;
       /* No padding: the widget background is the one and only text layer. */
        padding: 0;
        /* Hide scrollbars: their track drew a darker stripe down the box, which
           reads as the "shadow behind the text" the redesign removes. */
        scrollbar-size: 0 0;
        scrollbar-color: #0d1117;
    }

    #welcome-prompt-card PromptArea > .text-area--cursor-line,
    #dock-prompt-card PromptArea > .text-area--cursor-line {
        background: transparent;
    }

    /* No focus highlight ring inside the text area: the card border already
       communicates focus, and an inner band reads as an unwanted shadow. */
    #welcome-prompt-card PromptArea:focus, #dock-prompt-card PromptArea:focus {
        background: transparent;
        border: none;
    }

    #welcome-box-footer {
        width: 100%;
        height: 1;
        background: #0d1117;
        padding: 0 1;
    }

    #dock-box-footer {
        width: 100%;
        height: 1;
        background: #0d1117;
        padding: 0 1;
    }

    /* Footer baseline sits inside the card; give it a little breathing room
       above so the border and the footer text don't touch. */
    #welcome-box-footer, #dock-box-footer {
        margin-top: 0;
    }

    /* ---------------------------------------------------------------------
       Starter-prompt chips (replace the old help text line)
       --------------------------------------------------------------------- */
    # Starter prompts as an evenly-sized grid of compact pills. Equal 1fr
    # columns keep every chip the same width; short labels get padding rather
    # than truncation so nothing is cut off.
    #welcome-chips {
        width: 100%;
        height: auto;
        /* Every track the same explicit width: '1fr' divided the leftover
           space unevenly (rounding), which made two chips a cell wider. */
        grid-size: 5 2;
        grid-gutter: 0 0;
        grid-rows: 3;
        margin: 0;
        align: center middle;
    }

    .chip {
        /* Fixed width in every track: 'auto'/1fr resolved to 11 or 12 cells
           depending on label length, so the pills were visibly unequal. */
        width: 16;
        min-width: 16;
        max-width: 16;
        height: 3;
        max-height: 3;
        content-align: center middle;
        text-align: center;
        background: #0d1117;
        border: round #30363d;
        padding: 0 1;
        margin: 0;
    }

    .chip:focus {
        background: #1c2430;
        text-style: bold;
    }

    .box-model-tag {
        color: #f97316;
        text-style: bold;
    }

    .box-model-tag:hover {
        text-style: underline bold;
    }

    .box-mode-tag {
        color: #58a6ff;
        text-style: bold;
        margin-left: 1;
    }

    .box-mode-tag:hover {
        text-style: underline bold;
    }

    .box-tasks-tag {
        color: #8b949e;
        text-style: bold;
        margin-left: 1;
    }

    .box-tasks-tag:hover {
        text-style: underline bold;
        color: #e6edf3;
    }

    .phase-label {
        color: #58a6ff;
        text-style: bold;
        padding: 1 0 0 0;
    }

    /* Top Navigation Bar: + New session, toggle arrow, active session & project */
    #top-nav-bar {
        width: 100%;
        height: 1;
        dock: top;
        background: #0d1117;
        padding: 0 1;
    }

    #btn-new-session {
        height: 1;
        min-width: 15;
        background: #21262d;
        color: #58a6ff;
        border: none;
        padding: 0 1;
        margin-right: 1;
        text-style: bold;
    }

    #btn-new-session:hover {
        background: #30363d;
        color: #79c0ff;
    }

    #btn-toggle-sessions {
        height: 1;
        min-width: 3;
        width: 3;
        background: #21262d;
        color: #8b949e;
        border: none;
        padding: 0;
        margin-right: 1;
    }

    #btn-toggle-sessions:hover {
        background: #30363d;
        color: #e6edf3;
    }

    #top-session-tag {
        height: 1;
        color: #8b949e;
        padding: 0 1;
    }

    .box-context-tag {
        text-style: bold;
        margin-left: 1;
    }

    .box-rating-tag {
        display: none;
        height: 1;
        margin-left: 1;
        padding: 0 1;
        text-style: bold;
    }

    .box-footer-spacer {
        width: 1fr;
    }

    .box-hint-tag {
        color: #6e7681;
    }

    #welcome-commands {
        width: 100%;
        text-align: center;
        color: #6e7681;
        margin-top: 1;
    }

    /* Kept for backwards compatibility: no welcome screen uses this any more */

    /* =========================================================================
       Active Chat Log View
       ========================================================================= */
    #chat-view {
        display: none;
        height: 1fr;
        padding: 1 2;
        overflow-y: auto;
        scrollbar-size-vertical: 0;
    }

    /* Docked prompt box at bottom during chat — mirrors the welcome card */
    #dock-container {
        dock: bottom;
        display: none;
        background: #0d1117;
        padding: 0 2 1 2;
        height: auto;
    }

    /* Message rows */
    .message-row {
        height: auto;
        margin: 1 0;
        padding: 0 1;
    }

    .message-header {
        text-style: bold;
        margin-bottom: 0;
    }

    .role-user .message-header {
        color: #58a6ff;
    }

    .role-assistant .message-header {
        color: #f97316;
    }

    .role-system .message-header {
        color: #8b949e;
    }

    .role-tool .message-header {
        color: #eab308;
    }

    .role-search .message-header {
        color: #38bdf8;
    }

    .role-user .message-body {
        background: #21262d;
        color: #e6edf3;
        padding: 1 2;
        margin: 0 4 0 0;
        border-left: thick #58a6ff;
    }

    .role-assistant .message-body {
        color: #e6edf3;
        padding: 0 1;
        margin: 0;
    }

    .message-imprint {
        padding: 0 1;
        margin-top: 1;
        height: auto;
        display: none;
    }

    .role-system .message-body {
        color: #8b949e;
        text-style: italic;
        padding: 0 1;
    }

    .role-tool .message-body {
        background: #1c1917;
        color: #fde047;
        border-left: thick #eab308;
        padding: 1 2;
        margin: 0 2;
    }

    .role-search .message-body {
        background: #082f49;
        color: #bae6fd;
        border-left: thick #38bdf8;
        padding: 1 2;
        margin: 0 2;
    }

    /* Tool action cards (file ops + terminal commands) */
    .tool-card {
        height: auto;
        margin: 0 4;
        padding: 0;
        background: transparent;
        border: none;
        width: auto;
    }

    .tool-card-file {
        /* no border-left */
    }

    .tool-card-command {
        /* no border-left */
    }

    .tool-card-title {
        text-style: none;
        margin: 0;
        width: auto;
        color: #8b949e;
    }

    .tool-card-head {
        height: 1;
        margin: 0;
        padding: 0;
    }

    .tool-card-arrow {
        width: 2;
        margin: 0;
        padding: 0;
        color: #8b949e;
    }

    .tool-card-body {
        margin: 0 0 0 2;
        padding: 1 2;
        background: #161b22;
        border-left: solid #30363d;
        color: #e6edf3;
    }

    .tool-card-meta {
        margin: 0 0 0 2;
        padding: 0 2 1 2;
        background: #161b22;
        border-left: solid #30363d;
        text-align: right;
        color: #8b949e;
    }

    .tool-card:hover {
        /* no border on hover */
    }

    /* Thinking spinner block */
    #thinking-row {
        height: auto;
        margin: 1 0;
        padding: 0 1;
    }

    #active-stream-spinner {
        height: auto;
        margin: 0 0 1 1;
        padding: 0;
    }

    .thinking-text {
        color: #f97316;
        text-style: bold;
        padding: 0 1;
    }

    /* Subagent Suggestions interactive row */
    .suggestions-row {
        height: auto;
        margin: 1 0;
        padding: 0 1;
    }

    .suggestions-header {
        color: #38bdf8;
        text-style: bold;
        margin-bottom: 0;
    }

    .suggestions-options {
        background: #0d1117;
        border: tall #38bdf8;
        height: auto;
        max-height: 8;
        margin-top: 0;
    }
    """

    BINDINGS = [
        ("ctrl+c", "quit", "Quit"),
        ("ctrl+q", "quit", "Quit"),
        ("escape", "stop_generation", "Stop"),
    ]

    def action_stop_generation(self) -> None:
        # Escape while an interactive prompt (signature password, scan choice,
        # tool confirmation…) is pending cancels that prompt instead of doing
        # nothing — otherwise the awaiting flow would hang forever.
        pending = self._prompt_future
        if pending is not None and not pending.done():
            # Cancel only the prompt that is open right now: cancelling a shared
            # future could abort a later prompt the user never saw.
            pending.cancel()
            self._prompt_future = None
            self._pending_confirmation = None
            self.run_worker(self._add_system_message("[dim]Cancelled.[/dim]"))
            return
        if self._is_generating:
            self._stop_requested = True
            # Clean up all streaming UI elements
            if self._current_thinking_container:
                try:
                    self._current_thinking_container.remove()
                except Exception:
                    pass
                self._current_thinking_container = None
            if self._current_assistant_msg:
                try:
                    self._current_assistant_msg.remove()
                except Exception:
                    pass
                self._current_assistant_msg = None
            if self._stream_spinner:
                try:
                    self._stream_spinner.remove()
                except Exception:
                    pass
                self._stream_spinner = None
            # The user message is part of the conversation log and must stay
            # there; only the per-turn bookkeeping is cleared here.
            self._pinned_user_msg = None
            self._is_generating = False
            self.run_worker(self._add_system_message("[bold yellow]Generation stopped by user.[/bold yellow]"))

    def _build_prompt_blocks(self) -> Dict[str, str]:
        """Environment blocks injected into the active mode's own prompt.

        The mode owns the persona and the tool contract; these helpers only
        describe the surroundings (clock, search, subagents, memory, rules).
        A mode that does not request a block never sees it, so Learn never
        advertises a search tool it does not have.
        """
        from datetime import datetime

        cfg = load_config()
        search_enabled = cfg.get("enable_internet_search", True)
        thinking_enabled = cfg.get("enable_thinking", False)
        now_dt = datetime.now()
        current_date_str = now_dt.strftime("%A, %B %d, %Y")
        current_time_str = now_dt.strftime("%I:%M:%S %p")
        tz_str = now_dt.astimezone().tzname() or "Local"

        from phantombox.subagents import list_subagents

        active_subagents = list_subagents()
        if active_subagents:
            subagent_items = []
            for nick, s_info in active_subagents.items():
                role = s_info.get("role", "Helper")
                scripts = ", ".join(s_info.get("scripts", [])) if s_info.get("scripts") else "general"
                subagent_items.append(f"- `{nick}` (role: {role}; capabilities: {scripts})")
            subagents_block = (
                "SUBAGENTS\n"
                "Delegate a self-contained sub-task with `call_subagent(nickname, task)`.\n"
                + "\n".join(subagent_items) + "\n"
                "Use one of these exact nicknames; never invent one. Delegate only work you do "
                "not need to do inline yourself.\n"
            )
        else:
            subagents_block = (
                "SUBAGENTS\n"
                "No subagents are registered on this machine. Do not call `call_subagent`; the "
                "user can set one up with `/subagents setup <nickname> <model>`.\n"
            )

        if search_enabled:
            search_block = (
                "LIVE WEB SEARCH\n"
                f"The host clock says {current_date_str}, {current_time_str} ({tz_str}). Answer "
                "date/time questions from that clock; do not search for them.\n"
                "- For anything that changes with time - releases, prices, news, standings, 'the "
                "latest' - call `internet_search` before answering instead of guessing.\n"
                "- Never fabricate a fact or a source. If the search returns nothing useful, say so.\n"
            )
        else:
            search_block = (
                "LIVE WEB SEARCH\n"
                f"The host clock says {current_date_str}, {current_time_str} ({tz_str}). Answer "
                "date/time questions from that clock. Internet search is disabled in settings, so "
                "`internet_search` is not available: say plainly when an answer may be stale rather "
                "than inventing current facts.\n"
            )

        thinking_block = (
            "REASONING\n"
            "Before answering, think the problem through inside  thinking...</think>: check the "
            "facts, plan the tool calls, and test your logic. After </think>, output only the "
            "clean final answer.\n"
            if thinking_enabled
            else ""
        )

        rules_text = ""
        try:
            from phantombox.rules import read_rules

            rules_text = read_rules(get_workspace_dir())
        except Exception:
            rules_text = ""
        rules_block = (
            "PROJECT RULES (from .phantombox/rules.md - obey these on every prompt):\n"
            "<project_rules>\n"
            f"{rules_text}\n"
            "</project_rules>\n"
            if rules_text
            else ""
        )

        memory_block = (
            "SHARED MEMORY\n"
            "`memory` holds short notes that survive across sessions. Call `memory(action='list')` "
            "when earlier context could help, and `memory(action='add', ...)` only for a durable "
            "preference, decision or project fact. Never store secrets or API keys; project rules "
            "override memory notes.\n"
        )

        return {
            "date": current_date_str,
            "time": f"{current_time_str} {tz_str}",
            "search": search_block,
            "thinking": thinking_block,
            "subagents": subagents_block,
            "memory": memory_block,
            "rules": rules_block,
        }

    def _build_system_prompt(self) -> str:
        """Render the active mode's system prompt with live environment blocks.

        Every mode has its own persona and tool contract (see phantombox.modes);
        a mode is a job description, not a toggle on one generic assistant.
        """
        blocks = self._build_prompt_blocks()

        def block(key: str) -> str:
            value = blocks[key]
            return f"\n{value}" if value else ""

        return build_system_prompt(
            self.mode,
            workspace=str(get_workspace_dir()),
            date=blocks["date"],
            time=blocks["time"],
            rules=block("rules"),
            search=block("search"),
            thinking=block("thinking"),
            subagents=block("subagents"),
            memory=block("memory"),
        )

    def _sync_system_prompt(self) -> None:
        """Update system prompt in active conversation to reflect current settings."""
        new_prompt = self._build_system_prompt()
        if self.messages and self.messages[0].get("role") == "system":
            self.messages[0]["content"] = new_prompt
        else:
            self.messages.insert(0, {"role": "system", "content": new_prompt})

    def __init__(self, model_name: str, port: int):
        super().__init__()
        self.model_name = model_name
        self.port = port

        # Load persistent configuration
        cfg = load_config()
        self.user_name = cfg.get("user_name", "User")
        self.assistant_name = cfg.get("assistant_name", "Assistant")
        self.theme_color = cfg.get("theme_color", "#f97316")
        self.user_color = cfg.get("user_color", "#58a6ff")
        self.assistant_color = cfg.get("assistant_color", "#f97316")

        # Task mode (chat / learn / build / ask / debug / review). Chat and Ask
        # are ungated; the rest gate which models may be selected.
        self.mode: str = normalize_mode(cfg.get("mode", DEFAULT_MODE))

        # Plan & Build turn state. The task list is per session; the phase and
        # discovered tools live for one turn only.
        self.todos: list[dict] = []
        self._build_phase: str = ""
        self._turn_tool_defs: list[dict] = []
        self._search_signatures: set[str] = set()
        self._all_tools_used: bool = False
        self._skill_search_signatures: set[str] = set()

        # Subagents active in this session
        self.session_subagent: Optional[str] = None
        # Auto-assign if global_auto is set
        sub_cfg = cfg.get("subagents", {})
        if sub_cfg.get("global_auto") and sub_cfg.get("global_auto_nickname"):
            self.session_subagent = sub_cfg.get("global_auto_nickname")

        self.messages: List[dict] = [
            {"role": "system", "content": self._build_system_prompt()}
        ]
        self.in_welcome_mode = True

        # Interactive-prompt channel: the future the running command is waiting
        # on, plus lines typed while it was busy (see _await_prompt_answer).
        # _pending_confirmation mirrors an open prompt for callers that inspect it.
        self._prompt_future: Optional[asyncio.Future[str]] = None
        self._pending_confirmation: Optional[asyncio.Future[str]] = None
        self._prompt_log: List[tuple] = []
        # Set when the active model cannot use tools, so the user is told once.
        self._tools_disabled_notice_pending = False

        # Remote session state: set when this client connects to another
        # PhantomBox host (/server scan -> Sign In). While active, all host
        # settings/commands are read-only — users can only switch models,
        # interact with them, and search routes. Cleared on sign-out.
        self.remote_session: Optional[Dict[str, Any]] = None  # {host, port, username, url, token}

        # Generation control & stop handling
        self._is_generating: bool = False
        self._stop_requested: bool = False
        self._current_thinking_container: Optional[Container] = None
        self._current_assistant_msg: Optional[ChatMessage] = None
        self._pinned_user_msg: Optional[ChatMessage] = None
        self._stream_spinner: Optional[SpinnerThinking] = None

        # Most recent sent messages, shared by both prompt boxes for ↑/↓ recall.
        self._prompt_history: List[str] = []

        # Router attribution for the current turn ({model, provider, time, ...}).
        self._last_router_meta: Dict[str, Any] = {}

        # Session persistence via SQLite & DefaultProject
        # First-run UX: don't create a session until user actually starts chatting.
        # current_session_id = None means "no active session yet".
        try:
            init_sessions_db()
        except Exception:
            pass
        self.current_session_id: Optional[str] = None
        self.current_session_title: str = "New Session"
        self.current_session_project_dir: str = ""
        self._first_run: bool = True
        # Settings such as permission mode, search/thinking and path scopes are
        # stored per session; tell the config layer which session is active.
        # (will be called when session is created)
        try:
            self._restore_todos_for_scope()
        except Exception:
            pass

    def compose(self) -> ComposeResult:
        with Horizontal(id="top-nav-bar"):
            yield Button("+ New session", id="btn-new-session")
            yield Button("▼", id="btn-toggle-sessions")
            yield Label("", id="top-session-tag")

        with Container(id="welcome-container"):
            with Container(id="welcome-wrapper"):
                # Hero: the animated wordmark from logo.txt (no separate icon
                # columns or static brand banner any more).
                with Container(id="hero-row"):
                    yield HeroLogo(color=self.theme_color, id="hero-banner")
                # Prompt card: the colour layer reaches the card edges (no inner
                # shadow, no padding behind the text) and the box is taller.
                with Container(id="welcome-prompt-card"):
                    yield PromptArea(
                        placeholder="Ask phantombox anything, or type /help for commands...",
                        id="welcome-prompt",
                    )
                    with Horizontal(id="welcome-box-footer"):
                        yield Label(format_model_display_name(self.model_name), id="welcome-model-tag", classes="box-model-tag")
                        yield Label("", id="welcome-context-tag", classes="box-context-tag")
                        yield Label("", id="welcome-rating-tag", classes="box-rating-tag")
                        yield Static(classes="box-footer-spacer")
                        yield Label("", id="welcome-tasks-tag", classes="box-tasks-tag")
                        yield Label("", id="welcome-mode-tag", classes="box-mode-tag")
                # Starter prompts replace the old help line (the footer keeps /help).
                with Grid(id="welcome-chips"):
                    for label, prompt, color in WELCOME_CHIPS:
                        yield SuggestionChip(label, prompt, color, classes="chip")

        yield ChatLog(id="chat-view")

        with Container(id="dock-container"):
            with Container(id="dock-prompt-card"):
                yield PromptArea(
                    placeholder="Ask phantombox anything, or type /help for commands...",
                    id="dock-prompt",
                )
                with Horizontal(id="dock-box-footer"):
                    yield Label(format_model_display_name(self.model_name), id="dock-model-tag", classes="box-model-tag")
                    yield Label("", id="dock-context-tag", classes="box-context-tag")
                    yield Label("", id="dock-rating-tag", classes="box-rating-tag")
                    yield Static(classes="box-footer-spacer")
                    yield Label("", id="dock-tasks-tag", classes="box-tasks-tag")
                    yield Label("", id="dock-mode-tag", classes="box-mode-tag")

    def on_mount(self) -> None:
        self._apply_border_color(self.theme_color)
        self._update_status_model()
        self._update_top_bar()
        self._apply_hero()
        self.query_one("#welcome-prompt", PromptArea).focus()
        # Hot-load cloud provider model catalogs right when the chat opens so
        # /models shows the full list immediately.
        self._warm_provider_model_cache()
        # Restore and verify user session with a spinner on startup
        self._startup_user_status_check()

    def _startup_user_status_check(self) -> None:
        """Fetch and display user identity status with a spinner on chat startup."""
        async def _check():
            from phantombox.identity_store import IdentityCredentialStore
            cred = IdentityCredentialStore.load_credential()
            if not cred or not cred.get("token"):
                return
            from phantombox.identity import print_identity_status
            self._switch_to_chat()
            spin = await self._start_status("Checking session…")
            try:
                await asyncio.to_thread(
                    print_identity_status,
                    feedback_callback=lambda msg: self._call_later_threadsafe(self._add_system_message, msg),
                )
            finally:
                await self._stop_status(spin)

        asyncio.create_task(_check())

    def _warm_provider_model_cache(self) -> None:
        """Pre-fetch model catalogs from every connected provider at chat startup.

        Fills the in-memory model cache so /models lists full catalogs immediately,
        without requiring the user to re-save API keys via /providers --connect.
        """
        try:
            pids = list_connected_providers()
            async def _warm_and_refresh_tags():
                """Fetch catalogs then refresh the context tag: provider-reported
                context lengths arrive only after the catalog fetch, so the prompt
                box (and the send-gate) must re-read the limit once they land."""
                try:
                    await asyncio.gather(
                        *(fetch_provider_models(pid) for pid in pids
                          if pid != "phantombox")
                    )
                finally:
                    self._update_status_model()
            asyncio.create_task(_warm_and_refresh_tags())
        except Exception:
            # Never block chat startup over catalog warm-up failures
            pass

    def _apply_hero(self) -> None:
        """Keep the animated wordmark legible on the current terminal width.

        The logo's own animation is handled by HeroLogo. This only decides whether
        the full block art fits: terminals too narrow for it get the plain
        text fallback instead of a clipped / wrapped mark.
        """
        try:
            width = self.size.width
        except Exception:
            width = 0
        if not width:
            try:
                width = self.app.size.width
            except Exception:
                width = 0
        if not width:
            import shutil as _shutil
            width = _shutil.get_terminal_size((100, 30)).columns

        try:
            hero = self.query_one("#hero-banner", HeroLogo)
        except Exception:
            return
        if width >= branding.LOGO_MIN_WIDTH and branding.supports_blocks_lenient():
            hero.show_animation()
        else:
            hero.show_plain()

    def on_resize(self, event: events.Resize) -> None:
        """Re-check whether the animated logo fits when the terminal is resized."""
        if self.in_welcome_mode:
            self._apply_hero()

    async def on_suggestion_chip_selected(self, event: SuggestionChip.Selected) -> None:
        """A starter chip was clicked or activated: send its prompt."""
        prompt = (event.prompt or "").strip()
        if not prompt:
            return
        self._switch_to_chat()
        self._record_history(prompt)
        await self._send_user_message(prompt)

    def _record_history(self, text: str) -> None:
        """Push a sent message onto both prompt boxes' ↑/↓ history."""
        entry = (text or "").strip()
        if not entry:
            return
        history = getattr(self, "_prompt_history", None)
        if history is None:
            history = self._prompt_history = []
        if not history or history[-1] != entry:
            history.append(entry)
        del history[:-100]  # keep the most recent 100 messages
        for selector in ("#welcome-prompt", "#dock-prompt"):
            try:
                self.query_one(selector, PromptArea).set_history(history)
            except Exception:
                pass

    def _apply_border_color(self, hex_or_name: str) -> None:
        """Paint the prompt-box *border* and the selected-model tag.

        The inside of the box stays dark; /color <c> only swaps the accent that
        outlines it (and tints the model tag in the footer and the hero logo).
        """
        self.theme_color = hex_or_name
        for card_id in ("#welcome-prompt-card", "#dock-prompt-card"):
            try:
                card = self.query_one(card_id)
                card.styles.border = ("round", hex_or_name)
            except Exception:
                pass

        for footer_id in ("#welcome-box-footer", "#dock-box-footer"):
            try:
                self.query_one(footer_id).styles.background = "#0d1117"
            except Exception:
                pass

        for tag_id in ("#welcome-model-tag", "#dock-model-tag"):
            try:
                tag = self.query_one(tag_id, Label)
                tag.styles.color = hex_or_name
            except Exception:
                pass

        try:
            self.query_one("#hero-banner", HeroLogo).set_color(hex_or_name)
        except Exception:
            pass

    def _switch_to_chat(self) -> None:
        """Switch view from centered welcome banner to the active chat log.

        Any text typed into the welcome prompt is carried into the docked prompt,
        so the box the user is looking at keeps its content and its size (the
        docked card intentionally mirrors the welcome card's styling).

        Also creates a session if this is the first run (no session yet).
        """
        if self.in_welcome_mode and self._chat_view() is not None:
            # First run: create a session if we don't have one yet
            if self.current_session_id is None:
                self._create_initial_session()

            welcome_prompt = self.query_one("#welcome-prompt", PromptArea)
            dock_prompt = self.query_one("#dock-prompt", PromptArea)
            draft = welcome_prompt.text

            self.query_one("#welcome-container").styles.display = "none"
            self.query_one("#chat-view").styles.display = "block"
            self.query_one("#dock-container").styles.display = "block"
            self.in_welcome_mode = False

            # The hero is gone; stop its frame timer instead of animating
            # a hidden widget for the rest of the session.
            try:
                self.query_one("#hero-banner", HeroLogo).stop()
            except Exception:
                pass

            dock_prompt.set_history(self._prompt_history)
            # Match sizes before moving focus so the box never visibly jumps: the
            # docked card is the same height as the welcome card the user just
            # typed in (see PromptArea.MIN_LINES).
            dock_prompt.styles.height = welcome_prompt.styles.height
            dock_prompt.load_text(draft)
            dock_prompt.move_cursor(dock_prompt.document.end)
            dock_prompt.focus()

    def _switch_to_welcome(self) -> None:
        """Return to the centred welcome banner (used when a new empty session starts).

        Restores what _switch_to_chat hides: the welcome container comes back,
        the chat log and docked prompt hide, and the welcome prompt regains
        focus with its history so the user can start typing immediately.
        """
        if not self.in_welcome_mode and self._chat_view() is not None:
            self.query_one("#welcome-container").styles.display = "block"
            self.query_one("#chat-view").styles.display = "none"
            self.query_one("#dock-container").styles.display = "none"
            self.in_welcome_mode = True
            try:
                self.query_one("#welcome-prompt", PromptArea).focus()
            except Exception:
                pass

    def _create_initial_session(self) -> None:
        """Create the first session when user starts their first chat."""
        try:
            ws_dir = str(get_workspace_dir())
            self.current_session_id = create_session(
                title="New Session",
                model=self.model_name,
                project_dir=ws_dir,
            )
            self.current_session_title = "New Session"
            self.current_session_project_dir = ws_dir
            set_active_session(self.current_session_id)
            self._first_run = False
            todo_store.clear_todos(self._todo_scope())
            self.todos = []
            self._build_phase = ""
        except Exception:
            self.current_session_id = f"sess_{int(time.time())}"
            self.current_session_title = "New Session"
            self.current_session_project_dir = str(get_workspace_dir())
            self._first_run = False
        self._update_status_model()

    def _get_router_mode_suffix(self) -> str:
        """Effective routing mode suffix for the model tag, e.g. '/shuffle'.

        Priority matches the routing engine: overdrive > provider > shuffle.
        Exclusions are passive filtering and don't change the suffix, but are
        surfaced in /phantombox --routes * --status output.
        Returns '' when no special mode is engaged (plain adaptive routing).
        """
        if self.model_name not in ("phantombox/router", "router", "phantombox/subagents", "subagents"):
            return ""
        try:
            from phantombox.router import get_overdrive_model, get_provider_filter, is_shuffle_mode
            od = get_overdrive_model()
            if od:
                return "/overdrive"
            pf = get_provider_filter()
            if pf:
                return f"/{pf}"
            if is_shuffle_mode():
                return "/shuffle"
        except Exception:
            pass
        return ""

    def _todo_scope(self) -> str:
        return self.current_session_id or "default"

    def _restore_todos_for_scope(self) -> None:
        """Load this session's saved task list into the shared store."""
        saved_items: list = []
        saved_phase = ""
        if self.current_session_id:
            try:
                from phantombox.sessions import get_session_settings

                settings = get_session_settings(self.current_session_id)
                saved_items = settings.get("todos") or []
                saved_phase = str(settings.get("todo_phase") or "")
            except Exception:
                saved_items = []
        state = todo_store.hydrate_todos(self._todo_scope(), saved_items, saved_phase)
        self.todos = state["items"]

    def _persist_todos(self) -> None:
        """Write the task list into this session's settings (CLI sessions only)."""
        if not self.current_session_id:
            return
        try:
            from phantombox.sessions import get_session_settings, save_session_settings

            settings = get_session_settings(self.current_session_id)
            settings["todos"] = list(self.todos)
            settings["todo_phase"] = self._build_phase
            save_session_settings(self.current_session_id, settings)
        except Exception:
            pass

    def _refresh_todos(self) -> None:
        state = todo_store.get_state(self._todo_scope())
        self.todos = state["items"]
        self._update_todo_tag()

    def _update_todo_tag(self) -> None:
        """Render the clickable 'Tasks done/total ◐' tag in both footers."""
        if self.mode != "build":
            for selector in ("#welcome-tasks-tag", "#dock-tasks-tag"):
                try:
                    lbl = self.query_one(selector, Label)
                    lbl.update("")
                    lbl.styles.display = "none"
                except Exception:
                    pass
            return

        state = todo_store.get_state(self._todo_scope())
        self.todos = state["items"]
        total = state["total"]
        done = state["done"]
        phase_prefix = f"{phase_label(self._build_phase)} · " if self._build_phase else ""
        text = f"{phase_prefix}Tasks {done}/{total} {state['circle']}"
        for selector in ("#welcome-tasks-tag", "#dock-tasks-tag"):
            try:
                lbl = self.query_one(selector, Label)
                lbl.update(text)
                lbl.styles.display = "block"
            except Exception:
                pass

    def _open_todo_list(self) -> None:
        state = todo_store.get_state(self._todo_scope())
        self.todos = state["items"]
        self.push_screen(TodoListModal(self.todos, self._build_phase, theme_color=self.theme_color))

    def _messages_with_system_suffix(self, suffix: str) -> List[dict]:
        """Copy the conversation and append a turn-only system block.

        Anthropic accepts a single system block, so phase directives are merged
        into the existing system prompt instead of being appended as new system
        messages. The stored conversation is never mutated.
        """
        if not suffix:
            return [dict(message) for message in self.messages]
        messages = [dict(message) for message in self.messages]
        if messages and messages[0].get("role") == "system":
            first = dict(messages[0])
            first["content"] = str(first.get("content") or "") + "\n\n" + suffix
            messages[0] = first
        else:
            messages.insert(0, {"role": "system", "content": suffix})
        return messages

    def _phase_allowed_names(self, phase: str | None) -> Optional[set[str]]:
        allowed = phase_allowed_tools(self.mode, phase)
        if allowed is None:
            return None
        names = set(allowed) | {"todo"}
        # Analyze is prompt-only: the task ledger is its sole tool.
        if (phase or "").strip().lower() != "analyze":
            names |= set(META_TOOL_NAMES)
        return names

    def _filter_tool_defs_for_phase(
        self,
        definitions: List[Dict[str, Any]],
        phase: str | None,
    ) -> List[Dict[str, Any]]:
        allowed = self._phase_allowed_names(phase)
        if allowed is None:
            return list(definitions)
        return [
            tool for tool in definitions
            if str(tool.get("function", {}).get("name", "")) in allowed
        ]

    def _scope_tool_defs(self, definitions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Provider-scope and mode-scope a standard tool list."""
        from phantombox.providers import _model_tool_source, _tools_for_source, parse_model_identifier

        source = _model_tool_source(self.model_name)
        _p_info, raw_model = parse_model_identifier(self.model_name)
        scoped = _tools_for_source(source, definitions, raw_model or self.model_name)
        return filter_tools_for_mode(self.mode, scoped)

    def _activate_discovered_tools(
        self,
        active_defs: List[Dict[str, Any]],
        result: Any,
        phase: str | None,
    ) -> List[Dict[str, Any]]:
        allowed = self._phase_allowed_names(phase) if self.mode == "build" else None
        merged = activate_tools_from_result(
            active_defs,
            result,
            include_terminal=True,
            allowed_names=allowed,
        )
        merged = self._scope_tool_defs(merged)
        if phase:
            merged = self._filter_tool_defs_for_phase(merged, phase)
        return merged

    def _tools_for_active_model(self) -> List[Dict[str, Any]]:
        """Tool schemas to send this turn, scoped to the mode and the provider.

        Two cuts are applied, in order:

        * **mode** - every mode declares its own minimal toolbox in
          ``phantombox.modes`` (Learn: read_file only; Ask: none). A mode's
          prompt and its schemas must agree, so the schemas are filtered here.
        * **provider** - built-in PhantomBox tools plus the tools reachable from
          this model's provider, and nothing else.

        * ``phantombox/router`` -> the full pool, because the router re-pools per
          route before dispatch (see stream_router_completion).
        * a cloud or local model -> PhantomBox built-ins when tool support is
          True OR unknown. Withholding schemas from an endpoint we merely do not
          know about makes a model that was told it has tools emulate calls as
          plain text; the stream loop retries without tools if the endpoint
          rejects the tool payload.
        * a model known to reject tools -> empty list, with a notice and a
          turn-scoped instruction not to imitate tool calls.
        """
        from phantombox.capabilities import supports_tools
        from phantombox.providers import _model_tool_source, parse_model_identifier

        self._tools_disabled_notice_pending = False
        try:
            p_info, raw_model = parse_model_identifier(self.model_name)
            source = _model_tool_source(self.model_name)
            initial = get_initial_tool_definitions(mode=self.mode, include_terminal=True)

            if p_info and p_info.get("api_type") == "router":
                return self._scope_tool_defs(initial)

            tool_support = supports_tools(source, raw_model or self.model_name)
            if tool_support is False:
                self._tools_disabled_notice_pending = True
                return []

            # True or unknown: send the schemas. Unknown covers local llama.cpp
            # models and OpenAI-compatible gateways that are not in the
            # capability table. Withholding tools here is what caused models to
            # print <tool_call> text instead of calling tools.
            scoped = self._scope_tool_defs(initial)
            if not scoped and initial:
                self._tools_disabled_notice_pending = True
            return scoped
        except Exception:
            pass
        return self._scope_tool_defs(get_initial_tool_definitions(mode=self.mode))

    def _tool_prep_label(self) -> str:
        """Human-readable status for the tool-preparation phase of a turn."""
        return "Preparing tools…"

    def _update_top_bar(self) -> None:
        """Update top bar with current session title, attached project directory, and token count."""
        try:
            # Use session's project directory if available, otherwise fallback to workspace
            if self.current_session_project_dir:
                dir_display = self.current_session_project_dir
            else:
                dir_display = str(get_workspace_dir())
            
            # Show full path if it's not too long, otherwise show last 2 components
            dir_path = Path(dir_display)
            if len(str(dir_path)) > 50:
                # Show last 2 path components
                parts = dir_path.parts
                if len(parts) >= 2:
                    ws_name = str(Path(*parts[-2:]))
                else:
                    ws_name = dir_path.name
            else:
                ws_name = str(dir_path)
                
            tokens = estimate_token_count(self.messages)
            t_str = f"{tokens:,} tokens" if tokens > 0 else "0 tokens"
            txt = f"[bold #e6edf3]{self.current_session_title}[/bold #e6edf3]  [dim]•  dir: {ws_name}  •  {t_str}[/dim]"
            lbl = self.query_one("#top-session-tag", Label)
            lbl.update(txt)
        except Exception:
            pass

    def _update_rating_tag(self) -> None:
        """Show the Plan & Build rating badge beside the context meter.

        Only cloud ``provider:model`` identifiers are rated. Local llama.cpp
        models, the router, subagents and remote servers stay selectable without
        a label because they are the offline/fallback paths, not gated entries.
        """
        rating = None
        mid = (self.model_name or "").strip()
        if (
            self.mode == "build"
            and self.current_session_id is not None
            and mid
            and mid != "(no model selected)"
            and ":" in mid
            and not mid.startswith(("phantombox/", "server/"))
        ):
            rating = build_model_rating(mid)

        for selector in ("#welcome-rating-tag", "#dock-rating-tag"):
            try:
                lbl = self.query_one(selector, Label)
                if rating is None:
                    lbl.styles.display = "none"
                    try:
                        lbl.tooltip = None
                    except Exception:
                        pass
                    continue
                lbl.update(rating["label"])
                lbl.styles.background = rating["bg"]
                lbl.styles.color = rating["fg"]
                try:
                    tip = str(rating["description"])
                    score = rating.get("score")
                    bench = rating.get("bench")
                    if score is not None and bench:
                        tip += f" ({bench} {score:g}%)"
                    lbl.tooltip = tip
                except Exception:
                    pass
                lbl.styles.display = "block"
            except Exception:
                pass

    def _update_status_model(self) -> None:
        # The mode tag is session-independent, so it is refreshed first and
        # always -- including on the first-run screen before a session exists.
        self._update_mode_tag()
        self._update_todo_tag()
        self._update_rating_tag()

        # First-run UX: show placeholder until user picks model/project
        if self.current_session_id is None:
            # No session yet - show placeholders
            for selector in ("#welcome-model-tag", "#dock-model-tag"):
                try:
                    lbl = self.query_one(selector, Label)
                    lbl.update("[dim]Select a model[/dim]")
                except Exception:
                    pass
            for selector in ("#welcome-context-tag", "#dock-context-tag"):
                try:
                    lbl = self.query_one(selector, Label)
                    lbl.update("[dim]No project selected[/dim]")
                    lbl.styles.color = "#6e7681"
                except Exception:
                    pass
            self._update_top_bar()
            return

        # Normal mode: show actual model and context
        display_name = format_model_display_name(self.model_name) + self._get_router_mode_suffix()
        sess = self.remote_session or None
        if sess:
            display_name = f"[cyan]@ {sess.get('host')}:{sess.get('port')}[/cyan] {display_name}"
        ctx_info = get_context_marker_info(self.messages, self.model_name)

        icon = get_provider_icon_markup(self.model_name)
        if icon and icon.strip():
            tag_text = f"{icon} {display_name}"
        else:
            tag_text = display_name

        for selector in ("#welcome-model-tag", "#dock-model-tag"):
            try:
                lbl = self.query_one(selector, Label)
                lbl.update(tag_text)
            except Exception:
                pass

        for selector in ("#welcome-context-tag", "#dock-context-tag"):
            try:
                lbl = self.query_one(selector, Label)
                if self.model_name == "(no model selected)":
                    lbl.update("")
                else:
                    lbl.update(ctx_info["text"])
                    lbl.styles.color = ctx_info["color"]
            except Exception:
                pass

        self._update_top_bar()

        self._update_top_bar()

    def _update_mode_tag(self) -> None:
        """Render the clickable 'Mode: <label>' tag in both prompt footers."""
        text = f"Mode: {mode_info(self.mode)['label']}"
        for selector in ("#welcome-mode-tag", "#dock-mode-tag"):
            try:
                self.query_one(selector, Label).update(text)
            except Exception:
                pass

    def _open_mode_picker(self) -> None:
        """Open the mode toggle and apply the chosen mode."""
        def on_selected(chosen: str | None) -> None:
            target_prompt = (
                self.query_one("#welcome-prompt", PromptArea)
                if self.in_welcome_mode
                else self.query_one("#dock-prompt", PromptArea)
            )
            target_prompt.focus()
            if chosen:
                self.run_worker(self._set_mode(chosen))

        self.push_screen(ModePickerModal(self.mode), on_selected)

    async def _set_mode(self, mode: str, announce: bool = True) -> None:
        """Switch task mode, re-gate the active model and refresh the prompt."""
        new_mode = normalize_mode(mode)
        if new_mode == self.mode:
            return
        self.mode = new_mode
        try:
            set_config_val("mode", new_mode)
        except Exception:
            pass
        self._update_mode_tag()
        self._update_todo_tag()
        self._sync_system_prompt()
        self._update_status_model()

        if not announce:
            return

        info = mode_info(new_mode)
        bench = info.get("bench")
        lines = [f"Switched to [bold #58a6ff]{info['label']}[/bold #58a6ff] mode \u2014 {info['blurb']}."]
        if bench:
            short = BENCH_LABELS.get(bench, bench)
            lines.append(
                f"Only models scoring \u2265 {MODE_THRESHOLD:g}% on {short} can be selected "
                f"in this mode; [cyan]/models[/cyan] is filtered accordingly."
            )
            if self.model_name and self.model_name not in ("(no model selected)",):
                ok, reason = model_qualifies(new_mode, self.model_name)
                if not ok:
                    lines.append(
                        f"The active model [bold]{format_model_display_name(self.model_name)}[/bold] "
                        f"does not qualify ({reason}); pick a qualifying model with [cyan]/models[/cyan]."
                    )
        elif new_mode == "build":
            lines.append(
                "Every model is selectable here. Models are tagged "
                "[#ffffff on #16a34a] Recommended [/], [#000000 on #eab308] Medium [/], "
                "[#000000 on #f87171] Poor [/] or [#ffffff on #dc2626] Not Recommended [/] "
                "by SWE-bench or MMLU-Pro score; hover the tag in the prompt footer for details."
            )
        else:
            lines.append("Any model may be used in this mode.")
        await self._add_system_message("\n".join(lines))

    def _mode_filter(self, model_ids: list[str]) -> list[str]:
        """Drop models that cannot serve the active mode."""
        allowed, _rejected = filter_models_for_mode(self.mode, model_ids)
        return allowed

    async def _handle_mode_command(self, args: list[str], raw_arg: str) -> None:
        """Show or change the current task mode.

        ``/mode`` alone opens the picker; ``/mode <name>`` switches directly and
        prints the same gate summary as the footer toggle.
        """
        self._switch_to_chat()
        target = (raw_arg or "").strip()

        if not target:
            self._open_mode_picker()
            return

        if target.lower() in ("--list", "list", "--all"):
            await self._handle_mode_info()
            return

        # Report the requested mode even if it cannot be honoured, so a typo is
        # visible instead of silently landing on the default mode.
        requested = normalize_mode(target)
        squashed = re.sub(r"[^a-z]", "", target.lower())
        known = squashed in {re.sub(r"[^a-z]", "", m) for m in MODES} or squashed in {
            re.sub(r"[^a-z]", "", i["label"].lower()) for i in MODES.values()
        }
        if not known:
            names = ", ".join(f"[cyan]{m}[/cyan]" for m in MODE_ORDER)
            await self._add_system_message(
                f"[yellow]Unknown mode '{target}'.[/yellow] Choose one of: {names}."
            )
            return

        await self._set_mode(requested)

    async def _handle_mode_info(self) -> None:
        """Print the mode table with gates and the qualifying model count."""
        self._switch_to_chat()
        from phantombox.providers import list_connected_providers, fetch_cached_or_default_models

        connected = [p for p in list_connected_providers() if p != "phantombox"]
        pool: list[str] = []
        for pid in connected:
            pool.extend(f"{pid}:{m}" for m in fetch_cached_or_default_models(pid))

        lines = ["[bold]Task modes[/bold] \u2014 gated modes filter by benchmark; Plan & Build tags every model:\n"]
        for mid in MODE_ORDER:
            info = MODES[mid]
            bench = info.get("bench")
            marker = "[bold green]\u25cf[/bold green]" if mid == self.mode else " ○"
            if bench:
                label = BENCH_LABELS.get(bench, bench)
                gate = f"needs {label} \u2265 {MODE_THRESHOLD:g}%"
                allowed = [m for m in pool if model_qualifies(mid, m)[0]]
                count = f"{len(allowed)}" if pool else "?"
                gate += f"  \u2014 {count} of {len(pool)} connected models qualify" if pool else ""
            elif mid == "build":
                gate = "any model \u00b7 tagged by SWE/Pro score"
            else:
                gate = "any model"
            tools = mode_tool_summary(mid)
            lines.append(
                f"{marker} [bold]{info['label']}[/bold] \u2014 {info['blurb']}  "
                f"[dim]({gate} \u00b7 tools: {tools})[/dim]"
            )

        lines.append("\nSwitch with [cyan]/mode <name>[/cyan] or click [bold]Mode:[/bold] in the prompt box.")
        if not pool:
            lines.append("[dim]No cloud providers connected, so only local and router models are usable.[/dim]")
        await self._add_system_message("\n".join(lines))

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-new-session":
            await self._action_new_session()
        elif btn_id == "btn-toggle-sessions":
            self._open_sessions_overlay()

    def on_click(self, event: events.Click) -> None:
        # Clicking the prompt box model tag reveals the recent 5 models upbox
        target = getattr(event, "widget", None)
        target_id = getattr(target, "id", None)
        if target_id in ("welcome-model-tag", "dock-model-tag"):
            self._open_recent_models_popup()
        elif target_id in ("welcome-mode-tag", "dock-mode-tag"):
            self._open_mode_picker()
        elif target_id in ("welcome-tasks-tag", "dock-tasks-tag"):
            self._open_todo_list()

    def _open_recent_models_popup(self) -> None:
        """Reveal small upbox showing recent 5 models."""
        cfg = load_config()
        recent = cfg.get("recent_models", [])
        if not recent:
            recent = [self.model_name]
        elif self.model_name not in recent:
            recent.insert(0, self.model_name)

        def on_selected(chosen: str | None) -> None:
            target_prompt = (
                self.query_one("#welcome-prompt", PromptArea)
                if self.in_welcome_mode
                else self.query_one("#dock-prompt", PromptArea)
            )
            target_prompt.focus()
            if chosen and chosen != self.model_name:
                self.run_worker(self._switch_to_model(chosen))

        self.push_screen(RecentModelsModal(recent[:5], self.model_name, theme_color=self.theme_color), on_selected)

    async def _action_new_session(self) -> None:
        """Start a new chat session attached to DefaultProject."""
        if getattr(self, "current_session_id", None) and len(self.messages) > 1:
            try:
                save_chat_session(
                    self.current_session_title,
                    self.model_name,
                    self.messages,
                    session_id=self.current_session_id,
                    project_dir=str(get_workspace_dir()),
                )
            except Exception:
                pass

        new_sid = create_session(
            title="New Session",
            model=self.model_name,
            project_dir=str(get_default_project_dir()),
        )
        self.current_session_id = new_sid
        self.current_session_title = "New Session"
        self.current_session_project_dir = str(get_default_project_dir())
        try:
            set_active_session(new_sid)
        except Exception:
            pass
        set_workspace_dir(get_default_project_dir())
        todo_store.clear_todos(self._todo_scope())
        self.todos = []
        self._build_phase = ""
        self._update_todo_tag()

        self.messages = [{"role": "system", "content": self._build_system_prompt()}]
        chat_view = self.query_one("#chat-view", ChatLog)
        await chat_view.remove_children()

        self._switch_to_welcome()
        self._update_status_model()
        self._update_top_bar()
        self.notify("Started new session attached to DefaultProject.", title="New Session")

    def _open_sessions_overlay(self) -> None:
        """Open the sessions overlay showing horizontal blocks of all sessions."""
        if getattr(self, "current_session_id", None) and len(self.messages) > 1:
            try:
                save_chat_session(
                    self.current_session_title,
                    self.model_name,
                    self.messages,
                    session_id=self.current_session_id,
                    project_dir=str(get_workspace_dir()),
                )
            except Exception:
                pass

        def on_result(result: dict | None) -> None:
            target_prompt = (
                self.query_one("#welcome-prompt", PromptArea)
                if self.in_welcome_mode
                else self.query_one("#dock-prompt", PromptArea)
            )
            target_prompt.focus()

            if result and result.get("action") == "load":
                sid = result.get("session_id")
                if sid:
                    self.run_worker(self._load_session_by_id(sid))
            elif result and result.get("action") == "deleted_current":
                self.run_worker(self._action_new_session())

        self.push_screen(SessionsOverlayModal(self.current_session_id, theme_color=self.theme_color), on_result)

    async def _load_session_by_id(self, session_id: str) -> None:
        sdata = load_chat_session(session_id)
        if not sdata:
            await self._add_system_message(f"[red]Could not load session '{session_id}'.[/red]")
            return

        self.current_session_id = sdata["id"]
        self.current_session_title = sdata.get("title") or sdata.get("name") or "Session"
        self.current_session_project_dir = sdata.get("project_dir", "")
        try:
            set_active_session(self.current_session_id)
        except Exception:
            pass
        # Mode is session-scoped: pull this session's own mode (falling back to
        # the global default) so switching sessions restores its model gate.
        try:
            self.mode = normalize_mode(load_config().get("mode", DEFAULT_MODE))
            self._update_mode_tag()
        except Exception:
            pass
        try:
            self._restore_todos_for_scope()
            self._update_todo_tag()
        except Exception:
            pass
        if sdata.get("model") and sdata["model"] != "unknown":
            self.model_name = sdata["model"]
        if sdata.get("project_dir"):
            set_workspace_dir(sdata["project_dir"])

        loaded_msgs = sdata.get("messages", [])
        if loaded_msgs:
            self.messages = loaded_msgs
        else:
            self.messages = [{"role": "system", "content": self._build_system_prompt()}]

        chat_view = self.query_one("#chat-view", ChatLog)
        await chat_view.remove_children()
        chat_view.anchor(True)

        # Show loading spinner first
        loading_container = Container(
            Static("● Loading session…", classes="message-header"),
            SpinnerThinking(color=self.theme_color, label_text="Loading messages…"),
            id="session-loading-row",
            classes="message-row role-system",
        )
        await chat_view.mount(loading_container)
        self._scroll_after_append(chat_view, force=True)

        # Switch to chat view so user sees the spinner
        self._switch_to_chat()
        self._update_status_model()
        self._update_top_bar()

        # Render messages progressively in batches
        await self._render_loaded_messages(chat_view, loading_container)

        ws_name = Path(get_workspace_dir()).name
        await self._add_system_message(
            f"[green]Loaded session:[/green] [bold]{self.current_session_title}[/bold]\n"
            f"[dim]Model: {self.model_name}  •  Project: {ws_name}  •  Tokens: {sdata.get('token_count', 0):,}[/dim]"
        )

    async def _render_loaded_messages(self, chat_view: ChatLog, loading_container: Container) -> None:
        """Render a saved conversation exactly like live chat does.

        Rows are mounted in batches so a long history does not freeze the UI,
        but every message goes through the same widgets as the live path:
        ``ChatMessage`` for user/assistant text and the shared tool cards for
        tool calls. The mode's system prompt is never displayed.
        """
        def message_text(message: dict) -> str:
            """Normalize a saved message's content to displayable text.

            Sessions written by different providers/versions store content as a
            plain string, as a multimodal part list, or as None on tool-call
            turns. The live path always deals in strings, so the loaded path
            converts to the same shape before mounting a ChatMessage.
            """
            raw = message.get("content")
            if raw is None:
                return ""
            if isinstance(raw, str):
                return raw
            if isinstance(raw, list):
                parts: List[str] = []
                for part in raw:
                    if isinstance(part, str):
                        parts.append(part)
                    elif isinstance(part, dict):
                        text = part.get("text")
                        if isinstance(text, str):
                            parts.append(text)
                return "\n".join(parts)
            return str(raw)

        # Remove loading spinner
        try:
            await loading_container.remove()
        except Exception:
            pass
        
        # Batch size - render this many messages before yielding to event loop
        BATCH_SIZE = 5
        
        i = 0
        while i < len(self.messages):
            batch_end = min(i + BATCH_SIZE, len(self.messages))
            
            for idx in range(i, batch_end):
                m = self.messages[idx]
                r = m.get("role")
                c = message_text(m)
                
                if r == "user":
                    # Same widget, sender and colour as the live user bubble.
                    await chat_view.mount(
                        ChatMessage(self.user_name, c, "user", sender_color=self.user_color)
                    )
                    
                elif r == "assistant":
                    tool_calls = m.get("tool_calls") or []
                    
                    if c:
                        await chat_view.mount(
                            ChatMessage(self.assistant_name, c, "assistant", sender_color=self.assistant_color)
                        )
                    
                    for tc in tool_calls:
                        fn_name = tc.get("function", {}).get("name", "")
                        fn_args_str = tc.get("function", {}).get("arguments", "{}")
                        try:
                            fn_args = json.loads(fn_args_str) if fn_args_str else {}
                        except Exception:
                            fn_args = {}
                        
                        tool_result = ""
                        if idx + 1 < len(self.messages) and self.messages[idx + 1].get("role") == "tool":
                            tool_result = message_text(self.messages[idx + 1])
                        
                        if fn_name in ("create_file", "write_file", "edit_file", "delete_file"):
                            await self._render_file_tool_card(chat_view, fn_name, fn_args, tool_result)
                        elif fn_name in ("run_command", "execute_command"):
                            await self._render_command_card(chat_view, fn_name, fn_args, tool_result)
                        elif fn_name in ("read_file", "list_dir"):
                            await self._render_read_tool_card(chat_view, fn_name, fn_args, tool_result)
                        else:
                            await self._render_generic_tool_card(chat_view, fn_name, fn_args, tool_result)
                    
                elif r == "tool":
                    # Tool results are shown inside the assistant's tool card.
                    pass
                elif r == "system":
                    # System messages (prompts, rules) are for the model only.
                    pass
                else:
                    await chat_view.mount(ChatMessage(str(r or "Message").capitalize(), c, str(r or "system")))
            
            # Scroll to show new messages (follow tail while progressive loading)
            self._follow_latest(chat_view)
            
            # Yield to event loop to keep UI responsive
            await asyncio.sleep(0.01)
            
            i = batch_end
        
        # Keep following the live tail until the user scrolls away.
        chat_view.anchor(True)

    async def _render_file_tool_card(self, chat_view: ChatLog, fn_name: str, fn_args: dict, tool_result: str) -> None:
        """Render a file operation tool card for loaded session."""
        from phantombox.tools import compute_unified_diff
        import rich.markup
        
        op_labels = {"create_file": "Created file", "write_file": "Wrote file", "edit_file": "Edited file", "delete_file": "Deleted file"}
        op_icons = {"create_file": "✚", "write_file": "✎", "edit_file": "✎", "delete_file": "✖"}
        op_colors = {"create_file": "#3fb950", "write_file": "#eab308", "edit_file": "#eab308", "delete_file": "#f85149"}
        
        rel = fn_args.get("path", "?")
        color = op_colors.get(fn_name, "#eab308")
        title = f"[{color} bold]{op_icons.get(fn_name, '✎')} {op_labels.get(fn_name, fn_name)}[/{color} bold] · {rel}"
        
        # Try to reconstruct diff from tool_result or args
        body = "[#6e7681](no diff available)[/#6e7681]"
        if fn_name in ("create_file", "write_file") and fn_args.get("content") is not None:
            # For create/write, we have the new content
            after = fn_args.get("content", "")
            diff = compute_unified_diff("", after)
            body = build_diff_rich(diff, max_lines=12)
        elif fn_name == "edit_file" and fn_args.get("old_str") is not None and fn_args.get("new_str") is not None:
            old_str = fn_args.get("old_str", "")
            new_str = fn_args.get("new_str", "")
            diff = compute_unified_diff(old_str, new_str)
            body = build_diff_rich(diff, max_lines=12)
        elif fn_name == "delete_file":
            body = f"[#6e7681]Deleted file: {rich.markup.escape(rel)}[/#6e7681]"
        
        card = ToolActionCard(title, body, kind="file", action={"op": fn_name.replace("_file", ""), "path": rel, "diff": []})
        await chat_view.mount(card)

    async def _render_command_card(self, chat_view: ChatLog, fn_name: str, fn_args: dict, tool_result: str) -> None:
        """Render a shell command tool card for loaded session."""
        import rich.markup
        cmd = fn_args.get("command", "") or fn_args.get("path", "")
        safe_cmd = rich.markup.escape(cmd)
        if cmd:
            title = f"[#388bfd bold]⌘ Used Shell[/#388bfd bold] · [#e6edf3]{safe_cmd}[/#e6edf3]"
            if tool_result:
                preview = tool_result[:800]
                if len(tool_result) > 800:
                    preview += "… (truncated)"
                body = f"[#8b949e]{rich.markup.escape(preview)}[/#8b949e]"
            else:
                body = f"[#8b949e]worked in phantombox-dir$[/#8b949e] {safe_cmd}"
        else:
            title = f"[#388bfd bold]⌘ Used {rich.markup.escape(fn_name)}[/#388bfd bold]"
            body = "[#6e7681](no command recorded)[/#6e7681]"
        card = ToolActionCard(title, body, kind="command")
        await chat_view.mount(card)

    async def _render_read_tool_card(self, chat_view: ChatLog, fn_name: str, fn_args: dict, tool_result: str) -> None:
        """Render a read_file or list_dir tool card for loaded session."""
        import rich.markup
        
        if fn_name == "read_file":
            path = fn_args.get("path", "?")
            offset = fn_args.get("offset")
            limit = fn_args.get("limit")
            detail_parts = [f"Read file · {path}"]
            if offset is not None:
                detail_parts.append(f"from line {offset}")
            if limit is not None:
                detail_parts.append(f"{limit} lines")
            title = " · ".join(detail_parts)
            
            # Show preview of what was read
            if tool_result:
                preview = tool_result[:500]
                if len(tool_result) > 500:
                    preview += "… (truncated)"
                body = f"[#8b949e]{rich.markup.escape(preview)}[/#8b949e]"
            else:
                body = "[#6e7681](content not stored)[/#6e7681]"
        else:  # list_dir
            path = fn_args.get("path", ".")
            title = f"Listed folder · {path}"
            if tool_result:
                preview = tool_result[:500]
                if len(tool_result) > 500:
                    preview += "… (truncated)"
                body = f"[#8b949e]{rich.markup.escape(preview)}[/#8b949e]"
            else:
                body = "[#6e7681](listing not stored)[/#6e7681]"
        
        card = ToolActionCard(title, body, kind="tool", action=None)
        await chat_view.mount(card)

    async def _render_generic_tool_card(self, chat_view: ChatLog, fn_name: str, fn_args: dict, tool_result: str) -> None:
        """Render a generic tool card for loaded session."""
        import rich.markup
        from phantombox.tools import get_tool_definitions
        
        # Find friendly name
        friendly_names = {
            "internet_search": "Searched the web",
            "create_folder": "Created folder",
            "move_file": "Moved file",
            "copy_file": "Copied file",
            "search_files": "Searched files",
            "memory": "Updated shared memory",
            "call_subagent": "Called subagent",
            "run_python": "Ran Python",
            "run_node": "Ran Node",
            "git_status": "Checked git status",
            "git_diff": "Checked git diff",
            "get_current_datetime": "Read clock",
            "search_tools": "Searched tools",
            "all_tools": "Listed all tools",
            "search_skill": "Searched skills",
            "load_skill": "Loaded skill",
            "todo": "Updated task list",
        }
        friendly = friendly_names.get(fn_name, f"Used {fn_name}")
        
        detail = (
            fn_args.get("path")
            or fn_args.get("query")
            or fn_args.get("nickname")
            or fn_args.get("source_path")
            or ""
        )
        detail_str = f" · {rich.markup.escape(str(detail))}" if detail else ""
        
        if tool_result:
            preview = tool_result[:300]
            if len(tool_result) > 300:
                preview += "… (truncated)"
            body = f"[#8b949e]{rich.markup.escape(preview)}[/#8b949e]"
        else:
            body = ""
        
        card = ToolActionCard(f"{friendly}{detail_str}", body, kind="tool", action=None)
        await chat_view.mount(card)

    def _is_remote_session(self) -> bool:
        """True when this client is signed into a remote PhantomBox host.

        While active, everything host-side is read-only: users can only switch
        models, interact with them and search routes. Settings,
        provider keys, server user management etc. are blocked.
        """
        return bool(self.remote_session)

    def _remote_block_message(self) -> str:
        sess = self.remote_session or {}
        return (
            f"[bold red]Read-only mode:[/bold red] You are signed into host [cyan]{sess.get('host')}:{sess.get('port')}[/cyan]. "
            "Remote connections cannot change host settings or manage users. "
            "You can only switch models, chat with them and search routes. "
            "Sign out with [cyan]/server sign-out[/cyan] to unlock this device."
        )

    def _remote_blocks_command(self, cmd_line: str) -> bool:
        """Check if this slash command is blocked during a remote session.

        '/phantombox' route-search stays open; '/server' is allowed for the
        sign-out + status + scan paths only (the handler gates the rest).
        """
        if not self._is_remote_session():
            return False
        parts = cmd_line.split()
        if not parts:
            return False
        cmd = parts[0].lower()
        if cmd == "/phantombox":
            return False  # route search is open to remote users
        if cmd == "/server":
            subcmd = parts[1].lower() if len(parts) > 1 else ""
            return subcmd not in ("sign-out", "signout", "status", "scan", "--discover", "discover", "")
        if cmd in ("/providers", "/subagents", "/color", "/runtime", "/setup", "/settings"):
            return True
        return False

    def _chat_view(self) -> Optional[ChatLog]:
        """The chat log, or None while the app is shutting down.

        A background command can still be printing when the user quits; an
        unguarded query_one there raised NoMatches inside the worker and turned
        a normal exit into a crash.
        """
        try:
            return self.query_one("#chat-view", ChatLog)
        except Exception:
            return None

    def _follow_latest(self, chat_view: Optional[ChatLog]) -> None:
        """Follow new content only while the user is at the live tail.

        Textual's anchor is released as soon as the user scrolls away, so a
        streaming update must not drag the viewport back to the bottom while
        the user is reading earlier content.
        """
        if chat_view is None:
            return
        try:
            anchored = getattr(chat_view, "_anchored", False) and not getattr(
                chat_view, "_anchor_released", False
            )
            if anchored or chat_view.is_vertical_scroll_end:
                chat_view.scroll_end(animate=False)
        except Exception:
            pass

    def _scroll_after_append(self, chat_view: Optional[ChatLog], force: bool = False) -> None:
        """Scroll after a non-streaming append, or follow the tail while streaming."""
        if chat_view is None:
            return
        if force or not self._is_generating:
            chat_view.scroll_end(animate=False)
        else:
            self._follow_latest(chat_view)

    async def _add_system_message(self, text: str) -> None:
        chat_view = self._chat_view()
        if chat_view is None:
            return
        msg = ChatMessage("System", text, "system")
        await chat_view.mount(msg)
        self._scroll_after_append(chat_view)

    async def _finalize_pinned_message(self) -> None:
        """Clear per-turn bookkeeping.

        The user message already lives in the chronological conversation log,
        so there is nothing to move or re-mount here.
        """
        self._pinned_user_msg = None

    def _call_later_threadsafe(self, callback, *args) -> None:
        """Schedule an (async) callback on the app's message pump from any thread.

        Blocking helpers in phantombox.identity report progress through a plain
        callback that may fire from a worker thread; Textual's post_message
        (what call_later uses) is thread-safe, so this is safe either way and
        the coroutine runs on the UI loop.
        """
        try:
            self.call_later(callback, *args)
        except Exception:
            pass

    async def _start_status(self, label: str, color: str = "#38bdf8") -> "SpinnerThinking | None":
        """Mount a labelled spinner and return it (None if the view is unavailable).

        Callers must remove it in a finally block; a spinner left behind keeps
        animating and leaves the user stuck on a long operation.
        """
        try:
            chat_view = self.query_one("#chat-view", ChatLog)
            spinner = SpinnerThinking(color=color, label_text=label)
            await chat_view.mount(spinner)
            self._scroll_after_append(chat_view)
            return spinner
        except Exception:
            return None

    @staticmethod
    async def _stop_status(spinner) -> None:
        if spinner is None:
            return
        try:
            await spinner.remove()
        except Exception:
            pass

    async def _confirm_yes_no(self, question: str) -> bool:
        """Ask a y/n question in the chat log and wait for the answer.

        The typed answer is consumed here (see on_prompt_submitted's
        pending-prompt branch), so it never reaches the model.
        """
        await self._add_system_message(question)
        answer = (await self._await_prompt_answer("y/n")).strip().lower()
        if answer in _PROMPT_CANCELLED:
            return False
        return answer in ("y", "yes")

    async def _ask_input(self, prompt: str, default: str = "") -> str:
        """Ask the user for free text in the chat log and return the typed value.

        Uses the same pending-answer channel as _confirm_yes_no, so the answer
        is consumed by the interactive flow and never reaches the model.
        Returns the empty string when the user types nothing (or presses enter on
        an empty box with no default), and when the prompt is cancelled with Esc.
        """
        suffix = f" [dim](default: {default})[/dim]" if default else ""
        await self._add_system_message(prompt + suffix)
        answer = (await self._await_prompt_answer(prompt)).strip()
        if answer in _PROMPT_CANCELLED:
            return ""
        return answer or default

    def _prompt_is_pending(self) -> bool:
        """True while an interactive command is waiting for an answer."""
        return self._prompt_future is not None and not self._prompt_future.done()

    def _publish_prompt_answer(self, text: str) -> None:
        """Hand a typed line to the pending prompt, if there is one.

        Every answer the user types is recorded here as well, so a line typed
        while no prompt was up (e.g. just after a scan result, before the prompt
        was shown) still resolves the *next* prompt instead of being lost and
        leaving the flow waiting forever. The record only lives as long as one
        command run (see _handle_command) and stale lines are dropped.
        """
        # One open prompt consumes the line directly; buffering it too would
        # make the *next* prompt (e.g. the retry after a bad answer) replay it.
        if self._prompt_is_pending():
            self._prompt_future.set_result(text)
            return
        self._prompt_log.append((text, time.monotonic()))
        if len(self._prompt_log) > 32:
            del self._prompt_log[:-32]

    async def _await_prompt_answer(self, _label: str = "") -> str:
        """Wait for the next line the user submits; '' when cancelled (Esc).

        Answers are published by on_prompt_submitted (which is the one place the
        prompt box submits from) and buffered in _prompt_log, so an answer typed
        inside _PROMPT_GRACE_SECONDS of the wait being set up is used instead of
        ignored. Returns _PROMPT_CANCELLED on Esc / command cancellation.

        Cancellation is per-prompt (this future), never per-app: a late Esc from
        an earlier prompt must not abort the command that is now running.
        """
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        self._prompt_future = future
        self._pending_confirmation = future
        try:
            while self._prompt_log:
                text, when = self._prompt_log.pop(0)
                if time.monotonic() - when <= _PROMPT_GRACE_SECONDS:
                    return text
            return await future
        except asyncio.CancelledError:
            return _PROMPT_CANCELLED
        finally:
            if self._prompt_future is future:
                self._prompt_future = None
            if self._pending_confirmation is future:
                self._pending_confirmation = None

    async def _auto_save_session(self) -> None:
        """Persist current session to DB after each tool result / message."""
        if not self.current_session_id:
            return
        try:
            save_chat_session(
                title=self.current_session_title or "Untitled Session",
                model=self.model_name,
                messages=self.messages,
                project_dir=str(get_workspace_dir()),
                session_id=self.current_session_id,
                token_count=estimate_tokens_from_messages(self.messages),
            )
        except Exception:
            pass  # Never let auto-save failures interrupt the user

    async def _add_tool_message(self, tool_name: str, fn_args: dict | None = None, text: str = "") -> None:
        """Mount a compact step row for a non-file, non-shell tool.

        The result itself is never printed in the chat; only the step name and
        the argument that identifies what it acted on (path, query, nickname…).
        """
        import rich.markup

        chat_view = self.query_one("#chat-view")
        friendly = {
            "read_file": "Read file",
            "list_dir": "Listed folder",
            "create_folder": "Created folder",
            "move_file": "Moved file",
            "copy_file": "Copied file",
            "search_files": "Searched files",
            "memory": "Updated shared memory",
            "call_subagent": "Called subagent",
            "run_python": "Ran Python",
            "run_node": "Ran Node",
            "git_status": "Checked git status",
            "git_diff": "Checked git diff",
            "get_current_datetime": "Read clock",
            "search_tools": "Searched tools",
            "all_tools": "Listed all tools",
            "search_skill": "Searched skills",
            "load_skill": "Loaded skill",
            "todo": "Updated task list",
        }.get(tool_name, f"Used {tool_name}")
        args = fn_args or {}
        detail = (
            args.get("path")
            or args.get("query")
            or args.get("nickname")
            or args.get("source_path")
            or args.get("name")
            or ""
        )
        if tool_name in ("search_tools", "search_skill"):
            keywords = args.get("keywords") or []
            if isinstance(keywords, list):
                detail = ", ".join(str(item) for item in keywords)
        detail_str = f" · {rich.markup.escape(str(detail))}" if detail else ""
        action_text = str(args.get("action", "")) if tool_name in ("memory", "todo") else ""
        if action_text:
            detail_str += f" [#6e7681]({rich.markup.escape(action_text)})[/#6e7681]"

        # Show preview/result for certain tools
        body = ""
        if tool_name in ("read_file", "list_dir", "search_files") and text:
            preview = text[:500]
            if len(text) > 500:
                preview += "… (truncated)"
            body = f"[#8b949e]{rich.markup.escape(preview)}[/#8b949e]"
        elif tool_name == "create_folder" and text:
            body = f"[#8b949e]{rich.markup.escape(text)}[/#8b949e]"
        elif tool_name == "todo" and text:
            try:
                payload = json.loads(text)
                summary = str(payload.get("summary") or "")
            except Exception:
                summary = ""
            if summary:
                body = f"[#8b949e]{rich.markup.escape(summary)}[/#8b949e]"

        card = ToolActionCard(f"{friendly}{detail_str}", body, kind="tool", action=None)
        await chat_view.mount(card)
        self._scroll_after_append(chat_view)

    async def _add_file_action_card(self, tool_name: str, text: str) -> None:
        """Mount a collapsible file-step card with diff counters and preview."""
        from phantombox.tools import get_last_file_action

        chat_view = self.query_one("#chat-view")
        action = get_last_file_action()
        if not action or not action.get("diff"):
            # No diff recorded (external tool, read-only op): still show a
            # step row, but never dump the raw result into the chat.
            await self._add_tool_message(tool_name)
            return

        op = action.get("op", "edit")
        # Detect folder creation from the diff content
        is_folder = op == "create" and action.get("diff") and any("folder created" in str(d).lower() for d in action.get("diff", []))
        
        if is_folder:
            op_labels = {"create": "Created folder"}
            op_icons = {"create": "📁"}
            op_colors = {"create": "#3fb950"}
        else:
            op_labels = {"create": "Created file", "write": "Wrote file", "edit": "Edited file", "delete": "Deleted file"}
            op_icons = {"create": "✚", "write": "✎", "edit": "✎", "delete": "✖"}
            op_colors = {"create": "#3fb950", "write": "#eab308", "edit": "#eab308", "delete": "#f85149"}
        
        rel = action.get("path", "?")
        color = op_colors.get(op, "#eab308")
        title = f"[{color} bold]{op_icons.get(op, '✎')} {op_labels.get(op, op)}[/{color} bold] · {rel}"
        
        if is_folder:
            # Show folder creation path instead of diff
            folder_path = rel
            body = f"[#8b949e]Created folder at: {rich.markup.escape(folder_path)}[/#8b949e]"
        elif op == "delete":
            # Show deleted file path (no diff for deletions)
            body = f"[#6e7681]Deleted file: {rich.markup.escape(rel)}[/#6e7681]"
        else:
            body = build_diff_rich(action.get("diff", []), max_lines=12)
        
        card = ToolActionCard(title, body, kind="file", action=action)
        await chat_view.mount(card)
        self._scroll_after_append(chat_view)

    async def _add_command_card(self, tool_name: str, fn_args: dict, text: str) -> None:
        """Mount a collapsible shell step showing the command and its output."""
        import rich.markup

        chat_view = self.query_one("#chat-view")
        cmd = (fn_args or {}).get("command", "") or (fn_args or {}).get("path", "")
        safe_cmd = rich.markup.escape(cmd)
        if cmd:
            title = f"[#388bfd bold]⌘ Used Shell[/#388bfd bold] · [#e6edf3]{safe_cmd}[/#e6edf3]"
            if text:
                # Show command output preview
                preview = text[:800]
                if len(text) > 800:
                    preview += "… (truncated)"
                body = f"[#8b949e]{rich.markup.escape(preview)}[/#8b949e]"
            else:
                body = f"[#8b949e]worked in phantombox-dir$[/#8b949e] {safe_cmd}"
        else:
            title = f"[#388bfd bold]⌘ Used {rich.markup.escape(tool_name)}[/#388bfd bold]"
            body = "[#6e7681](no command recorded)[/#6e7681]"
        card = ToolActionCard(title, body, kind="command")
        await chat_view.mount(card)
        self._scroll_after_append(chat_view)

    async def _add_search_indicator(self, pages_count: int, query: str = "") -> None:
        chat_view = self.query_one("#chat-view")
        if pages_count <= 0:
            label = "Searched the web"
        elif pages_count == 1:
            label = "Searched 1 page"
        else:
            label = f"Searched {pages_count} pages"

        # The search row is rendered with plain Text, not markup, so the query
        # must stay raw here or its brackets would leak into the chat.
        if query:
            content = f"🔍 {label} for '{query}'"
        else:
            content = f"🔍 {label}"
        msg = ChatMessage("Internet Search", content, "search")
        await chat_view.mount(msg)
        self._scroll_after_append(chat_view)

    async def on_suggestions_row_selected(self, event: SuggestionsRow.Selected) -> None:
        """When user clicks or presses Enter on a suggestion, immediately submit it as user message."""
        chosen_prompt = event.suggestion_text.strip()
        if chosen_prompt:
            self._switch_to_chat()
            await self._send_user_message(chosen_prompt)

    async def on_prompt_area_submitted(self, event: PromptArea.Submitted) -> None:
        raw_text = event.value.strip()
        if not raw_text:
            if self._prompt_is_pending():
                self._publish_prompt_answer("")
            return

        # Slash commands are recalled with ↑/↓ just like chat messages.
        if raw_text.startswith("/"):
            self._record_history(raw_text)

        # Check for /stop immediately
        if raw_text.lower() in ("/stop", "/cancel", "/abort"):
            if self._is_generating:
                self._stop_requested = True
                # Clean up all streaming UI elements
                if self._current_thinking_container:
                    try:
                        await self._current_thinking_container.remove()
                    except Exception:
                        pass
                    self._current_thinking_container = None
                if self._current_assistant_msg:
                    try:
                        await self._current_assistant_msg.remove()
                    except Exception:
                        pass
                    self._current_assistant_msg = None
                if self._stream_spinner:
                    try:
                        await self._stream_spinner.remove()
                    except Exception:
                        pass
                    self._stream_spinner = None
                self._is_generating = False
                await self._add_system_message("[bold yellow]Generation stopped by user.[/bold yellow]")
            else:
                await self._add_system_message("No model generation is currently running.")
            return

        # A pending prompt (tool confirmation, scan choice, password…) consumes
        # this line. Slash commands stay slash commands even while a prompt is
        # open, except an explicit answer ("y", a number, an address), so a
        # half-finished scan can never swallow the next command.
        if self._prompt_is_pending() and (
            not raw_text.startswith("/") or _PROMPT_ANSWER_RE.match(raw_text)
        ):
            self._publish_prompt_answer(raw_text)
            return

        # Handle slash commands
        if raw_text.startswith("/"):
            # Run as a background worker: interactive commands (signature setup,
            # scan…) await a pending-confirmation future, and the
            # answer arrives as the NEXT Submitted message. Awaiting here would
            # deadlock the message pump (the future could never resolve).
            self.run_worker(
                self._run_command_cached(raw_text),
                exclusive=False,
                group="command",
            )
            return

        # Regular user message -> ensure chat view is active
        self._switch_to_chat()
        await self._send_user_message(raw_text)

    async def _run_command_cached(self, cmd_line: str) -> None:
        """Run one slash command, including anything it waits for.

        Interactive commands (scan, sign-in, confirmations) keep their prompt
        alive across an idle UI. A worker that awaits a prompt while Textual's
        idle task cache kicks in had its coroutine thrown away mid-await, so the
        app sat there with no pending prompt and no way to finish the command.
        Only the fast part ("is this a slash command?") is cached.
        """
        with self.prevent("textual._cache"):
            await self._handle_command(cmd_line)

    async def _handle_command(self, cmd_line: str) -> None:
        parts = cmd_line.split()
        if not parts:
            return
        # A new command starts a fresh prompt run: drop answers buffered while
        # no command was waiting for one, so they can never satisfy this run.
        # (A line that already fed an open prompt was popped, not buffered.)
        self._prompt_log.clear()
        cmd = parts[0].lower()

        # Remote-session gate: everything host-side is read-only while signed
        # into another host. Route search (/phantombox) and sign-out stay open.
        if self._remote_blocks_command(cmd_line):
            await self._add_system_message(self._remote_block_message())
            return

        args = parts[1:]
        raw_arg = cmd_line[len(parts[0]):].strip()

        if cmd in ("/exit", "/quit", "/q"):
            self.exit()
            return

        if cmd in ("/stop", "/cancel", "/abort"):
            if self._is_generating:
                self._stop_requested = True
                # Clean up all streaming UI elements
                if self._current_thinking_container:
                    try:
                        await self._current_thinking_container.remove()
                    except Exception:
                        pass
                    self._current_thinking_container = None
                if self._current_assistant_msg:
                    try:
                        await self._current_assistant_msg.remove()
                    except Exception:
                        pass
                    self._current_assistant_msg = None
                if self._stream_spinner:
                    try:
                        await self._stream_spinner.remove()
                    except Exception:
                        pass
                    self._stream_spinner = None
                self._is_generating = False
                await self._add_system_message("[bold yellow]Generation stopped by user.[/bold yellow]")
            else:
                await self._add_system_message("No model generation is currently running.")
            return

        if cmd in ("/thinking", "/reasoning"):
            await self._handle_thinking_toggle(raw_arg)
            return

        if cmd in ("/providers", "/provider"):
            await self._handle_providers_command(args, raw_arg)
            return

        if cmd in ("/settings", "/config"):
            await self._handle_settings_command(args)
            return

        if cmd in ("/search", "/web", "/internet"):
            await self._handle_settings_command(["search"] + args)
            return

        if cmd == "/user":
            await self._handle_user_command(args, raw_arg)
            return

        if cmd == "/api":
            await self._handle_api_command(args)
            return

        if cmd in ("/assistant", "/asssiatnt", "/asst"):
            await self._handle_assistant_command(args, raw_arg)
            return

        if cmd in ("/color", "/theme"):
            await self._handle_color_command(args, raw_arg)
            return

        if cmd == "/server":
            await self._handle_server_command(args, raw_arg)
            return

        if cmd in ("/subagents", "/subagent", "/subangents", "/subangent"):
            await self._handle_subagents_command(args, raw_arg)
            return

        if cmd == "/phantombox":
            await self._handle_phantombox_command(args, raw_arg)
            return

        if cmd in ("/mode", "/modes"):
            await self._handle_mode_command(args, raw_arg)
            return

        if cmd in ("/tasks", "/todo"):
            self._switch_to_chat()
            self._open_todo_list()
            return

        if cmd == "/models":
            if raw_arg:
                if "--thinking" in raw_arg.lower():
                    t_val = ""
                    for i, a in enumerate(args):
                        if a.lower() == "--thinking" and i + 1 < len(args):
                            t_val = args[i + 1]
                            break
                        elif a.lower().startswith("--thinking="):
                            t_val = a.split("=", 1)[1]
                            break
                    await self._handle_thinking_toggle(t_val)
                else:
                    await self._switch_to_model(raw_arg)
            else:
                await self._open_models_picker_async()
            return

        if cmd in ("/clear", "/new"):
            keep_context = "--keep-context" in args or "--keep" in args
            if not keep_context:
                self.messages = [
                    {
                        "role": "system",
                        "content": self._build_system_prompt(),
                    }
                ]
            self._update_status_model()
            chat_view = self.query_one("#chat-view", ChatLog)
            await chat_view.remove_children()
            self._switch_to_chat()
            if keep_context:
                await self._add_system_message("Chat history cleared. Context preserved.")
            else:
                await self._add_system_message("Session and context cleared.")
            return

        if cmd == "/compress":
            await self._handle_compress_command(args, raw_arg)
            return

        if cmd == "/help":
            if "--usage" in [a.lower() for a in args] or "--usage" in raw_arg.lower():
                self._switch_to_chat()
                await self._add_system_message(self._usage_guide_text())
                return
            self._switch_to_chat()
            help_text = (
                "Available commands:\n"
                "  • /help --usage - Full guide: model choice, context, rules, memory, settings, tool cards\n"
                "  • /stop - Stop the model from answering (or press Esc)\n"
                "  • /mode - Switch task mode (Learn, Plan & Build, Ask, Debug, Review). Each mode only\n"
                "    allows models proven good at that job — /models is filtered to match.\n"
                "  • /mode <name> - Switch mode directly (or /mode --list to see gates & model counts)\n"
                "  • /tasks - Show the Plan & Build task list (or click Tasks in the prompt box)\n"
                "  • /models --thinking <yes|no> - Toggle deep reasoning / thinking mode (or /thinking yes|no)\n"
                "  • /phantombox --routes - Show (or rescan) every cloud model returning 200 OK\n"
                "  • /models - Switch between local models & connected cloud models\n"
                "  • /settings - Open interactive permissions & tool scope settings\n"
                "  • /settings search <on|off> - Toggle live internet search (or /search on|off)\n"
                "  • /settings mode <restricted|custom|full_access> - Set permission mode\n"
                "  • /settings read <path|*> - Set allowed folder/file scope inside phantombox-dir\n"
                "  • /settings write <path|*> - Set allowed folder/file scope inside phantombox-dir\n"
                "  • /providers --connect - Connect cloud model provider API keys (OpenRouter, Groq, Claude...)\n"
                "  • /providers list - List connected providers, key status & model counts\n"
                "  • /providers --refresh - Re-fetch model catalogs now (bypasses the 24h cache)\n"
                "  • /user --signin - Sign in via terminal with PhantomBox Identity\n"
                "  • /user --signout - Sign out and revoke identity session\n"
                "  • /user --status - Check active identity sign-in status\n"
                "  • /user <name> - Set user name for this session\n"
                "  • /api keys - List your Core API keys (must be signed in)\n"
                "  • /api keys create - Create a new Core API key (must be signed in)\n"
                "  • /api keys delete <id> - Revoke a Core API key by ID (must be signed in)\n"
                "  • /api keys --help - Show Core API key commands and usage (must be signed in)\n"
                "  • /user --color <color> - Set user display name color (e.g. /user --color cyan)\n"
                "  • /user --global <name> - Save user name permanently across sessions\n"
                "  • /assistant <name> - Set assistant name for this session\n"
                "  • /assistant --color <color> - Set assistant display name color\n"
                "  • /color <color> - Change prompt border color\n"
                "  • /server - View server status, users & signup auth mode\n"
                "  • /server start \\[port] - Start LAN AI server on this device\n"
                "  • /server close (or /server stop) - Close and stop LAN server\n"
                "  • /server scan - Scan the network for other PhantomBox servers (shows device type)\n"
                "  • /server --connect <host:port> - Connect to another server (interactive sign-in)\n"
                "  • /server sign-out - End the remote session (returns to normal mode)\n"
                "  • /server config <open|approval|email> - Set signup auth mode for this host\n"
                "  • /server user <name> <password> - Create user (host-side, approved immediately)\n"
                "  • /server user --approvals - View & approve/deny pending signups\n"
                "  • /server users - List approved users and pending signups\n"
                "  • /server discoverable <on|off> - Set broadcast discovery for phones/laptops\n"
                "  • /server --signature - Server Integrity Signature (status | setup | enroll | unenroll <name>)\n"
                "  • /server remotes - List connected remote servers\n"
                "  • /subagents - Manage subagents & automated helpers\n"
                "  • /subagents --help - Detailed subagents commands\n"
                "  • /subagents setup <nickname> <model> \\[role] - Register a subagent\n"
                "  • /subagents scripts - View or assign automation scripts\n"
                "  • /subagents --list - List all registered subagents\n"
                "  • /subagents rm <nickname> - Delete a subagent\n"
                "  • /subagents --global auto \\[nickname] - Auto-assign subagent globally across sessions\n"
                "  • /subagents auto \\[nickname] - Assign helper subagent to current session\n"
                "  • /phantombox --routes - Show every cloud model returning 200 OK\n"
                "  • /phantombox --routes rescan - Re-ping all cloud models now and rebuild verified routes\n"
                "  • /phantombox --routes rescan <provider> - Quick rescan of a single provider's routes\n"
                "  • /phantombox --routes exclude|include|shuffle|overdrive|provider - Advanced route controls\n"
                "  • /phantombox --routes --status - Show routing mode states & current prompt tag\n"
                "  • /phantombox --router - View Smart Router status, settings & verified routes\n"
                "  • /clear - Reset conversation (use /clear --keep-context to clear chat but keep context)\n"
                "  • /compress - Summarize conversation into a compact context block\n"
                "  • /exit - Exit chat"
            )
            await self._add_system_message(help_text)
            return

        # Unknown slash command
        self._switch_to_chat()
        await self._add_system_message(f"Unknown command: {cmd}. Type /help for available commands.")

    def _usage_guide_text(self) -> str:
        """Return the long-form usage guide shown by /help --usage."""
        return (
            "[bold #58a6ff]PhantomBox usage guide — work smarter with models[/bold #58a6ff]\n\n"

            "[bold]1. Choose the right model[/bold]\n"
            "  • [cyan]/models[/cyan] opens the picker. The footer of the prompt box shows the current model and its context usage.\n"
            "  • Fast/small local models are cheap and good for edits, summaries and small scripts. Use a large cloud model when the task needs planning, long files or careful reasoning.\n"
            "  • [cyan]/phantombox --routes[/cyan] lists cloud models that answered the last health probe; [cyan]/phantombox --routes rescan[/cyan] re-checks now.\n"
            "  • The context meter is approximate (about 3.8 characters per token). Anything above roughly 80% leaves little room for the reply.\n"
            "  • NVIDIA models default to a 1M-token window when the provider does not report one; provider-reported limits always win.\n"
            "  • A huge context is not free: it costs tokens, latency and money. Prefer a fresh session plus a short task summary over carrying a giant history.\n\n"

            "[bold]2. Prompt for results, not conversation[/bold]\n"
            "  • State the goal, the files or folders involved, and what “done” means. Example: “Fix the failing test in src/app.py; run pytest afterwards and show the result.”\n"
            "  • For multi-step work ask for a short plan first, then approve it. This prevents a model from rewriting half the project.\n"
            "  • Give paths relative to the workspace. The model's file tools only work inside the workspace directory shown in the prompt footer.\n"
            "  • Ask for verification explicitly (“run the tests”, “read the file back”). Models are optimistic; verification keeps them honest.\n"
            "  • If an answer is wrong, say what is wrong and paste the error. A precise correction beats restarting the chat.\n\n"

            "[bold]3. Read the tool cards instead of the raw dump[/bold]\n"
            "  • While the model works you see step rows such as [bold]Write file[/bold], [bold]Read file[/bold] or [bold]Used Shell[/bold]. The chat no longer dumps tool output.\n"
            "  • Click a step's down arrow to expand it. File steps show the change size, e.g. [green]+153[/green] [red]-4[/red].\n"
            "  • Click those numbers to open the diff panel on the right: filename, counts, green added lines, red removed lines and grey unchanged context. Close it with the small X at the top right (or Esc).\n"
            "  • Shell steps show the command that ran, not its full output. Ask the model to summarise output when you need the details.\n"
            "  • A step with no diff numbers created or deleted a file rather than changing existing lines.\n\n"

            "[bold]4. Sessions, projects and their rules[/bold]"
            "\n"
            "  • The sessions panel (▼ in the top bar) lists every chat. Enter opens the actions menu; rename, change the attached project directory, or delete.\n"
            "  • Deleting the session you are in closes it and starts a fresh one. Deleted sessions stay deleted, including router sessions.\n"
            "  • Each session remembers its project directory. Opening a directory automatically creates [bold].phantombox/rules.md[/bold] inside it.\n"
            "  • That rules file is read on every prompt for this session and project. Put stack, commands, conventions and hard “do not” rules there instead of repeating them in chat.\n"
            "  • Rules apply to the session's attached directory, so two projects can have different rules at the same time.\n\n"

            "[bold]5. Per-session settings[/bold]\n"
            "  • [cyan]/settings[/cyan] changes the current session only: permission mode, read/write scope, internet search, thinking and per-tool auto-approval.\n"
            "  • Switching sessions restores that session's own settings; it does not change other chats or the defaults for new sessions.\n"
            "  • Restricted asks before tool runs. Custom auto-runs only the tools you tick. Full access runs everything — use it only in a disposable project.\n"
            "  • [cyan]/settings search on|off[/cyan], [cyan]/settings mode <restricted|custom|full_access>[/cyan], [cyan]/settings read <path|*>[/cyan] and [cyan]/settings write <path|*>[/cyan] are the quick forms.\n\n"

            "[bold]6. Shared memory[/bold]\n"
            "  • The model has a [bold]memory[/bold] tool for durable notes: user preferences, decisions, project facts that matter in later sessions.\n"
            "  • It is not a chat log and not a secret store. Never save API keys, passwords or private data there.\n"
            "  • Ask “remember that I prefer X” to make the model write a note; ask “what do you remember about this project?” to make it list notes.\n"
            "  • Memory is shared across sessions, while rules are per project. Rules win when they conflict.\n\n"

            "[bold]7. Context hygiene[/bold]\n"
            "  • [cyan]/clear[/cyan] wipes the conversation but keeps the session shell. [cyan]+ New session[/cyan] starts a clean session attached to the default project.\n"
            "  • Long outputs, huge files and repeated tool dumps eat context fastest. Ask for a summary or for the relevant section only.\n"
            "  • If the model starts forgetting earlier instructions, save the important facts with the memory tool or into the rules file, then start a new session.\n"
            "  • The context guard refuses requests that clearly exceed the selected model's limit; switch model or start a new chat instead of forcing it.\n\n"

            "[bold]8. Everyday commands[/bold]\n"
            "  • [cyan]/models[/cyan] pick a model  •  [cyan]/models --thinking yes|no[/cyan] toggle deep reasoning\n"
            "  • [cyan]/tasks[/cyan] open the Plan & Build task list  •  [cyan]/settings[/cyan] session settings\n"
            "  • [cyan]/providers --connect[/cyan] add provider keys  •  [cyan]/providers list[/cyan] check them\n"
            "  • [cyan]/phantombox --routes[/cyan] verified routes  •  [cyan]/stop[/cyan] cancel a run  •  [cyan]/help[/cyan] command list\n"
            "  • [cyan]/clear --keep-context[/cyan] wipe chat but preserve context  •  [cyan]/compress[/cyan] summarize conversation\n"
            "  • [cyan]/user <name>[/cyan] and [cyan]/assistant <name>[/cyan] rename speakers for this session; add [cyan]--global[/cyan] to persist the name.\n"
            "  • [cyan]/server ...[/cyan] shares this machine as a LAN server  •  [cyan]/subagents ...[/cyan] manages helper agents.\n\n"

            "[bold]9. Safety habits[/bold]\n"
            "  • Keep permission mode on Restricted or Custom unless you trust the task and the project is disposable.\n"
            "  • Review file diffs before accepting a larger change; the right-side diff panel is the fastest way.\n"
            "  • Do not paste secrets into chat. Use environment variables and tell the model the variable name instead.\n"
            "  • Provider icons come from the bundled PNGs and are rendered with chafa when installed; otherwise a simpler block/emoji badge is used."
        )

    async def _handle_settings_command(self, args: list[str]) -> None:
        if not args:
            self._open_settings_modal()
            return

        subcmd = args[0].lower()
        cfg = load_config()

        if subcmd == "mode" and len(args) > 1:
            target_mode = args[1].lower()
            if target_mode in ("restricted", "custom", "full_access"):
                set_config_val("permission_mode", target_mode)
                self._switch_to_chat()
                await self._add_system_message(f"Permission mode set to: [bold #f97316]{target_mode}[/bold #f97316]")
            else:
                self._switch_to_chat()
                await self._add_system_message("Invalid mode. Choose: restricted, custom, or full_access.")
            return

        if subcmd == "read" and len(args) > 1:
            path_val = args[1]
            set_config_val("allowed_read_paths", [path_val])
            self._switch_to_chat()
            await self._add_system_message(f"Allowed read scope set to: [bold]{path_val}[/bold]")
            return

        if subcmd == "write" and len(args) > 1:
            path_val = args[1]
            set_config_val("allowed_write_paths", [path_val])
            self._switch_to_chat()
            await self._add_system_message(f"Allowed write scope set to: [bold]{path_val}[/bold]")
            return

        if subcmd in ("search", "online", "internet"):
            if len(args) > 1:
                val_str = args[1].lower().strip()
                if val_str in ("on", "true", "yes", "1", "enable", "enabled"):
                    target_val = True
                elif val_str in ("off", "false", "no", "0", "disable", "disabled"):
                    target_val = False
                elif val_str in ("toggle",):
                    target_val = not cfg.get("enable_internet_search", True)
                else:
                    self._switch_to_chat()
                    await self._add_system_message(
                        f"Unknown search option '[bold]{val_str}[/bold]'. Use [cyan]/settings search on[/cyan] or [cyan]/settings search off[/cyan]."
                    )
                    return
            else:
                target_val = not cfg.get("enable_internet_search", True)
            set_config_val("enable_internet_search", target_val)
            self._sync_system_prompt()
            self._switch_to_chat()
            status_text = "[bold green]enabled[/bold green]" if target_val else "[bold red]disabled[/bold red]"
            await self._add_system_message(f"Online internet search is now {status_text}.")
            return

        self._open_settings_modal()

    async def _handle_compress_command(self, args: list[str], raw_arg: str) -> None:
        """Compress chat history into a summary to reduce context usage."""
        self._switch_to_chat()
        
        # Need at least some messages to compress
        if len(self.messages) <= 1:
            await self._add_system_message("Nothing to compress — chat is already minimal.")
            return
        
        await self._add_system_message("[dim]Compressing conversation history…[/dim]")
        
        # Build a summarization prompt
        system_prompt = (
            "You are a context compressor. Summarize the following conversation "
            "into a concise but comprehensive summary that preserves:\n"
            "- Key decisions and conclusions\n"
            "- Important facts, code patterns, and file changes mentioned\n"
            "- User preferences and project context\n"
            "- Any outstanding tasks or next steps\n\n"
            "Write in a neutral, third-person style. Be thorough but concise. "
            "The summary will replace the conversation history for context purposes."
        )
        
        # Format messages for summarization
        conv_text = []
        for msg in self.messages[1:]:  # Skip system prompt
            role = msg.get("role", "unknown")
            content = msg.get("content", "") or ""
            if role == "tool":
                # Skip tool result details, just note the tool was used
                tool_name = msg.get("name", "tool")
                conv_text.append(f"[{role}: {tool_name}] executed")
            elif role == "assistant":
                # Truncate very long assistant messages
                if len(content) > 2000:
                    content = content[:2000] + "… (truncated)"
                conv_text.append(f"[{role}] {content}")
            else:
                if len(content) > 1000:
                    content = content[:1000] + "… (truncated)"
                conv_text.append(f"[{role}] {content}")
        
        full_conversation = "\n\n".join(conv_text)
        
        try:
            # Use the current model to summarize via provider infrastructure
            from phantombox.providers import (
                parse_model_identifier,
                get_provider_key,
                _chat_completion,
                _openai_base_body,
                _prepare_messages,
                _tools_for_model,
                _provider_headers,
                _provider_body_extras,
            )
            
            p_info, raw_model_id = parse_model_identifier(self.model_name)
            
            if not p_info:
                # Local model via llama.cpp server
                from phantombox.runtime import get_port
                port = get_port()
                if not port:
                    await self._add_system_message("[red]No local model server running. Start one with /start[/red]")
                    return
                
                url = f"http://127.0.0.1:{port}/v1/chat/completions"
                headers = {}
                body = _openai_base_body(
                    self.model_name,
                    [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": f"Summarize this conversation:\n\n{full_conversation}"}
                    ],
                    [],  # No tools needed for summarization
                )
                body["max_tokens"] = 2000
                body["temperature"] = 0.3
                label = f"local:{self.model_name}"
            else:
                # Remote provider (cloud or router)
                if p_info.get("api_type") == "router" or p_info["id"] == "phantombox":
                    # For router, use the first connected provider's model
                    from phantombox.router import stream_router_completion
                    # Build a simple request for the router
                    summary_messages = [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": f"Summarize this conversation:\n\n{full_conversation}"}
                    ]
                    # Use a simple approach: collect the full response from router
                    full_summary = ""
                    async for delta in stream_router_completion(
                        messages=summary_messages,
                        tools=[],
                        enable_subagents_mode=False,
                    ):
                        if delta.get("content"):
                            full_summary += delta["content"]
                    summary = full_summary.strip()
                else:
                    # Standard cloud provider
                    api_key = get_provider_key(p_info["id"])
                    if not api_key:
                        await self._add_system_message(f"[red]No API key for provider '{p_info['name']}'. Run /providers --connect[/red]")
                        return
                    
                    base_url = p_info["base_url"].rstrip("/")
                    url = f"{base_url}/chat/completions"
                    headers = {
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    }
                    headers.update(_provider_headers(p_info, api_key))
                    
                    body = _openai_base_body(
                        raw_model_id,
                        _prepare_messages(p_info["id"], [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": f"Summarize this conversation:\n\n{full_conversation}"}
                        ]),
                        _tools_for_model(p_info["id"], raw_model_id, []),
                    )
                    body["max_tokens"] = 2000
                    body["temperature"] = 0.3
                    body.update(_provider_body_extras(p_info["id"], raw_model_id))
                    label = p_info["name"]
            
            # Make the completion request
            if p_info and (p_info.get("api_type") == "router" or p_info["id"] == "phantombox"):
                # Already handled above
                pass
            else:
                resp = await _chat_completion(url, headers, body, label, raw_model_id)
                summary = resp["choices"][0]["message"]["content"].strip()
            
            # Replace message history with just system + summary
            self.messages = [
                {"role": "system", "content": self._build_system_prompt()},
                {"role": "assistant", "content": f"[Previous conversation compressed]\n\n{summary}"}
            ]
            
            # Clear and rebuild chat view
            chat_view = self.query_one("#chat-view", ChatLog)
            await chat_view.remove_children()
            
            # Show the summary in chat
            from rich.markdown import Markdown
            await self._add_system_message("Conversation compressed. Summary:")
            msg = ChatMessage("System", summary, "system")
            await chat_view.mount(msg)
            self._scroll_after_append(chat_view)
            
            # Update context indicator
            self._update_status_model()
            
        except Exception as e:
            await self._add_system_message(f"[red]Compression failed: {e}[/red]")

    async def _handle_thinking_toggle(self, val_str: str) -> None:
        self._switch_to_chat()
        cfg = load_config()
        cur = cfg.get("enable_thinking", False)
        clean = val_str.lower().strip()
        if clean in ("yes", "y", "on", "true", "1", "enable", "enabled"):
            target_val = True
        elif clean in ("no", "n", "off", "false", "0", "disable", "disabled"):
            target_val = False
        elif clean in ("", "toggle"):
            target_val = not cur
        else:
            await self._add_system_message(
                f"Invalid option '[bold]{clean}[/bold]'. Use [cyan]/models --thinking yes[/cyan] or [cyan]/models --thinking no[/cyan]."
            )
            return

        set_config_val("enable_thinking", target_val)
        self._sync_system_prompt()
        status_text = "[bold green]enabled[/bold green]" if target_val else "[bold red]disabled[/bold red]"
        await self._add_system_message(f"Model thinking / deep reasoning mode is now {status_text}.")

    async def _handle_providers_command(self, args: list[str], raw_arg: str) -> None:
        """Handle /providers — cloud LLM provider keys & model catalogs."""
        self._switch_to_chat()
        if not args or args[0].lower() in ("--connect", "-c", "connect", "gui", "modal"):
            self._open_providers_modal()
            return

        subcmd = args[0].lower()
        if subcmd in ("--refresh", "refresh", "reload"):
            from phantombox.providers import invalidate_catalog, fetch_provider_models, list_connected_providers as _lcp
            invalidate_catalog()
            pids = [p for p in _lcp() if p != "phantombox"]
            if not pids:
                await self._add_system_message("[yellow]No providers connected — nothing to refresh.[/yellow]")
                return
            await self._add_system_message(f"[dim]Refreshing model catalogs for {len(pids)} provider(s)…[/dim]")
            results = await asyncio.gather(*(fetch_provider_models(p, force=True) for p in pids), return_exceptions=True)
            ok = sum(1 for r in results if isinstance(r, list) and r)
            await self._add_system_message(
                f"[green]Catalog refresh complete:[/green] {ok}/{len(pids)} provider(s) returned models."
                + (" [yellow]The rest failed — check keys/network.[/yellow]" if ok < len(pids) else "")
            )
            return

        if subcmd == "list":
            connected = [p for p in list_connected_providers() if p != "phantombox"]
            if not connected:
                await self._add_system_message(
                    "No external providers connected yet.\n"
                    "Use [cyan]/providers --connect[/cyan] to connect OpenRouter, Groq, Claude, OpenAI, Gemini, NVIDIA, etc."
                )
            else:
                from phantombox.providers import catalog_cache_age, CATALOG_TTL_SECONDS
                from phantombox.router import get_verified_models

                routes = get_verified_models()
                route_counts: Dict[str, int] = {}
                for v in routes:
                    rp = (v.get("provider") or "").lower()
                    route_counts[rp] = route_counts.get(rp, 0) + 1

                lines = ["[bold]Connected Providers (models only)[/bold]"]
                for pid in connected:
                    p = get_provider(pid)
                    p_name = p["name"] if p else pid
                    key = get_provider_key(pid)
                    key_state = "[green]key set[/green]" if key else "[yellow]no key[/yellow]"

                    models = fetch_cached_or_default_models(pid)
                    age = catalog_cache_age(pid)
                    if not models:
                        model_state = "[yellow]0 models (catalog unavailable)[/yellow]"
                    elif age is None:
                        model_state = f"{len(models)} model(s)"
                    else:
                        age_txt = f"{int(age // 3600)}h" if age >= 3600 else f"{int(age // 60)}m"
                        expiry = "" if age <= CATALOG_TTL_SECONDS else " [yellow](stale)[/yellow]"
                        model_state = f"{len(models)} model(s), cached {age_txt} ago{expiry}"

                    n_routes = route_counts.get(pid.lower(), 0)
                    route_state = (
                        f"[green]{n_routes} verified route(s)[/green]" if n_routes
                        else "[dim]no verified routes (run /phantombox --routes rescan)[/dim]"
                    )

                    # Tool support is a property of the *models*, so report it
                    # truthfully rather than claiming the provider supplies tools.
                    from phantombox.capabilities import supports_tools
                    capable = sum(1 for m in models if supports_tools(pid, m) is True)
                    incapable = sum(1 for m in models if supports_tools(pid, m) is False)
                    if not models:
                        tools_state = "[dim]n/a[/dim]"
                    elif incapable == 0:
                        tools_state = f"[dim]{capable}/{len(models)} models accept tools (local[/dim] [dim]tools)[/dim]"
                    else:
                        tools_state = f"[dim]{capable}/{len(models)} models accept tools, {incapable} cannot[/dim]"

                    lines.append(f"  • [green]●[/green] [bold]{p_name}[/bold] ([dim]{pid}[/dim])")
                    lines.append(f"      key: {key_state}  •  catalog: {model_state}")
                    lines.append(f"      routes: {route_state}  •  {tools_state}")

                lines.append(
                    "\n[dim]Per provider: 'models' are the live catalog from that provider; 'routes' are the models "
                    "that answered a 200 OK probe; 'accept tools' is how many of its models can call tools. "
                    "All tool execution is local to PhantomBox.[/dim]"
                )
                lines.append("Switch models using [cyan]/models[/cyan].")
                await self._add_system_message("\n".join(lines))
            return

        if subcmd == "disconnect" and len(args) > 1:
            target_pid = args[1].lower()
            set_provider_key(target_pid, "")
            await self._add_system_message(f"Provider '[bold]{target_pid}[/bold]' disconnected.")
            return

        self._open_providers_modal()

    def _open_providers_modal(self) -> None:
        def on_closed(_) -> None:
            target_prompt = (
                self.query_one("#welcome-prompt", PromptArea)
                if self.in_welcome_mode
                else self.query_one("#dock-prompt", PromptArea)
            )
            target_prompt.focus()

        self.push_screen(ProvidersConnectModal(theme_color=self.theme_color), on_closed)

    def _open_settings_modal(self) -> None:
        def on_closed(_) -> None:
            self._sync_system_prompt()
            target_prompt = (
                self.query_one("#welcome-prompt", PromptArea)
                if self.in_welcome_mode
                else self.query_one("#dock-prompt", PromptArea)
            )
            target_prompt.focus()

        self.push_screen(SettingsModal(theme_color=self.theme_color), on_closed)
        def on_closed(_) -> None:
            self._sync_system_prompt()
            target_prompt = (
                self.query_one("#welcome-prompt", PromptArea)
                if self.in_welcome_mode
                else self.query_one("#dock-prompt", PromptArea)
            )
            target_prompt.focus()

        self.push_screen(SettingsModal(theme_color=self.theme_color), on_closed)

    async def _handle_api_command(self, args: list[str]) -> None:
        """Handle /api keys [list|create|delete <id>|--help] inside chat.

        Mirrors `phantombox --api keys ...`: lists the authenticated user's
        Core API keys in a line-free table, creates keys with a two-step
        prompt (name, optional dd/mm/yyyy expiry), and revokes keys by ID.
        The existing PhantomBox Identity session is reused - no extra login.
        """
        from phantombox import api_keys

        self._switch_to_chat()

        async def _feedback(msg: str) -> None:
            await self._add_system_message(msg)

        # Parse args: user may type `/api keys`, `/api keys create`, `/api keys delete <id>`,
        # `/api keys --help`, or shorthand `/api list`, `/api create`, etc.
        keys_args = list(args)
        if keys_args and keys_args[0].lower() == "keys":
            keys_args.pop(0)

        sub = keys_args[0].lower() if keys_args else "list"

        if sub in ("--help", "-h", "help"):
            await _feedback(
                "Core API Key Management Commands:\n"
                "[dim]Note: You must be signed in with PhantomBox Identity (/user --signin) to interact with these services.[/dim]\n"
                "  • /api keys - List all API keys in a line-free table\n"
                "  • /api keys create - Create a new API key (prompts for name & expiry)\n"
                "  • /api keys delete <id> - Revoke an API key by ID\n"
                "  • /api keys --help - Show this help message"
            )
            return

        if sub in ("list", ""):
            token, _session_err = api_keys._get_session_token()
            if not token:
                if _session_err:
                    await _feedback(f"[bold red][ERROR][/bold red] {_session_err}")
                else:
                    await _feedback("[yellow]Not signed in. Run /user --signin to authenticate first.[/yellow]")
                return

            spin = await self._start_status("Fetching API keys…")
            try:
                client = api_keys.ApiKeysClient()
                ok, keys, err = await asyncio.to_thread(client.list_keys, token)
            finally:
                await self._stop_status(spin)

            if not ok:
                await _feedback(f"[bold red][ERROR][/bold red] {err or 'Failed to retrieve API keys.'}")
                return

            if not keys:
                await _feedback("[yellow]No API keys found. Create one with /api keys create.[/yellow]")
                return

            records = [api_keys.normalize_key_record(k) for k in keys if isinstance(k, dict)]
            if not records:
                await _feedback("[bold red][ERROR][/bold red] Malformed response: unexpected key-list format.")
                return

            lines, _ = api_keys.build_keys_table(records)
            await _feedback("\n".join(lines))
            return

        if sub == "create":
            token, _session_err = api_keys._get_session_token()
            if not token:
                await _feedback(
                    "[yellow]Not signed in. Run /user --signin to authenticate first.[/yellow]"
                )
                return

            name = (await self._ask_input("Enter a name for the new API key:")).strip()
            if not name:
                await _feedback("[bold red][ERROR][/bold red] No key name entered. Key creation cancelled.")
                return

            while True:
                raw = (await self._ask_input(
                    "Expiry date (dd/mm/yyyy, or press enter for never):"
                )).strip()
                if not raw:
                    expires_payload = None
                    break
                parsed = api_keys._parse_expiry_date(raw)
                if parsed is None:
                    await _feedback("[bold red][ERROR][/bold red] Invalid date format. Use dd/mm/yyyy (e.g. 31/12/2026), or press enter for never.")
                    continue
                if parsed < datetime.date.today():
                    await _feedback("[bold red][ERROR][/bold red] Expiry date cannot be in the past. Use dd/mm/yyyy (e.g. 31/12/2026), or press enter for never.")
                    continue
                expires_payload = api_keys._expiry_to_payload(raw)
                break

            spin = await self._start_status("Creating API key…")
            try:
                ok, data, err = await asyncio.to_thread(
                    api_keys.ApiKeysClient().create_key, token, name, expires_payload
                )
            finally:
                await self._stop_status(spin)

            if not ok:
                await _feedback(f"[bold red][ERROR][/bold red] {err or 'Key creation failed.'}")
                return

            plaintext = None
            for field in ("api_key", "key", "token", "plaintext", "value", "secret", "full_key"):
                value = data.get(field)
                if isinstance(value, str) and value:
                    plaintext = value
                    break
            if not plaintext and isinstance(data.get("key"), dict):
                inner = data["key"]
                for field in ("api_key", "key", "token", "plaintext", "value", "secret", "full_key"):
                    value = inner.get(field)
                    if isinstance(value, str) and value:
                        plaintext = value
                        break

            await _feedback("[bold green]Key created successfully.[/bold green]")
            if plaintext:
                await _feedback(f"[bold green]Your API key is {plaintext}[/bold green]")
            await _feedback(f"[bold orange1]{api_keys.CREATE_WARNING}[/bold orange1]")
            return

        if sub == "delete":
            if len(keys_args) < 2:
                await _feedback("[bold red][ERROR][/bold red] Missing key ID. Usage: /api keys delete <id>")
                return
            spin = await self._start_status("Revoking API key…")
            try:
                await asyncio.to_thread(
                    api_keys.run_keys_delete,
                    keys_args[1],
                    lambda msg: self._call_later_threadsafe(self._add_system_message, msg),
                )
            finally:
                await self._stop_status(spin)
            return

        await _feedback(
            f"[bold red][ERROR][/bold red] Unknown keys command '{sub}'. Available: list, create, delete"
        )

    async def _handle_user_command(self, args: list[str], raw_arg: str) -> None:
        self._switch_to_chat()

        if "--signin" in args or "signin" in args:
            from phantombox.identity import (
                AuthClient,
                IdentityCredentialStore,
                _extract_token_and_user,
            )
            client = AuthClient()

            # Check if user is already signed in with an active valid session
            stored_cred = IdentityCredentialStore.load_credential()
            if stored_cred and stored_cred.get("token"):
                cached_user = stored_cred.get("user") or {}
                cached_email = cached_user.get("email")
                spin = await self._start_status("Validating existing session…")
                try:
                    valid, session_data, _ = await asyncio.to_thread(client.get_session, stored_cred["token"])
                finally:
                    await self._stop_status(spin)

                if valid:
                    _, user_info = _extract_token_and_user(session_data, default_email=cached_email or "")
                    stored_user = dict(cached_user)
                    stored_user.update({k: v for k, v in user_info.items() if v})
                    curr_email = stored_user.get("email") or cached_email or "User"
                    await self._add_system_message(
                        f"[yellow]Already signed in as {curr_email}. Use /user --signout first if you wish to switch accounts.[/yellow]"
                    )
                    return
                elif cached_email:
                    # Session token is still cached locally and valid
                    await self._add_system_message(
                        f"[yellow]Already signed in as {cached_email}. Use /user --signout first if you wish to switch accounts.[/yellow]"
                    )
                    return

            # 1. Initial spinner
            spinner = await self._start_status("Authenticating…")
            await asyncio.sleep(0.3)
            await self._stop_status(spinner)

            # 2. Email prompt
            email_raw = await self._ask_input("Enter your email:")
            if not email_raw:
                await self._add_system_message("[yellow]No email entered. Sign-in cancelled.[/yellow]")
                return

            email = email_raw.strip().lower()

            # Lookup
            spin = await self._start_status("Looking up account…")
            try:
                lookup_ok, lookup_data, lookup_err = await asyncio.to_thread(client.lookup, email)
            finally:
                await self._stop_status(spin)

            if not lookup_ok:
                await self._add_system_message(f"[bold red][ERROR][/bold red] {lookup_err}")
                return

            account_exists = bool(lookup_data.get("account_exists", False))

            if not account_exists:
                # New user flow
                await self._add_system_message("Looks like you're a new user. We welcome you")
                await self._add_system_message("Please input a strong password (8-20 characters, uppercase, lowercase, number, special char):")
                pw = await self._ask_input("Password:")
                if not pw:
                    await self._add_system_message("[yellow]Password cannot be empty. Registration cancelled.[/yellow]")
                    return

                confirm_pw = await self._ask_input("Confirm password:")
                if pw != confirm_pw:
                    await self._add_system_message("[bold red][ERROR][/bold red] Passwords do not match. Registration cancelled.")
                    return

                spin = await self._start_status("Sending verification code…")
                try:
                    reg_ok, reg_data, reg_err = await asyncio.to_thread(client.register, email, pw, confirm_pw)
                finally:
                    await self._stop_status(spin)

                if not reg_ok:
                    await self._add_system_message(f"[bold red][ERROR][/bold red] {reg_err}")
                    return

                server_msg = reg_data.get("message") or f"A verification code has been sent to {email}."
                await self._add_system_message(f"[bold cyan]{server_msg}[/bold cyan]")

                otp = await self._ask_input("Enter the verification code sent to your email:")
                if not otp:
                    await self._add_system_message("[yellow]No verification code entered. Registration cancelled.[/yellow]")
                    return

                spin = await self._start_status("Verifying code…")
                try:
                    v_ok, v_data, v_err = await asyncio.to_thread(client.register_verify, email, otp.strip())
                finally:
                    await self._stop_status(spin)

                if not v_ok:
                    await self._add_system_message(f"[bold red][ERROR][/bold red] {v_err}")
                    return

                token, user_info = _extract_token_and_user(v_data, default_email=email)
                if not token:
                    token = v_data.get("token") or "active_session"

                IdentityCredentialStore.save_credential(
                    token,
                    user=user_info,
                    expires_at=v_data.get("expires_at"),
                )
                uid = user_info.get("user_id") or "N/A"
                pub_id = user_info.get("public_id") or "N/A"
                await self._add_system_message(
                    f"[bold green]Welcome {email}.[/bold green]\n"
                    f"Your User Id is {uid}\n"
                    f"Your Public Id is {pub_id}"
                )
                return

            else:
                # Existing user flow
                pw = await self._ask_input("Enter your password:")
                if not pw:
                    await self._add_system_message("[yellow]Password cannot be empty. Sign-in cancelled.[/yellow]")
                    return

                spin = await self._start_status("Authenticating…")
                try:
                    login_ok, login_data, login_err = await asyncio.to_thread(client.login, email, pw)
                finally:
                    await self._stop_status(spin)

                if not login_ok:
                    await self._add_system_message(f"[bold red][ERROR][/bold red] {login_err}")
                    return

                await self._add_system_message("Requesting verification code…")
                server_msg = login_data.get("message") or f"A verification code has been sent to {email}."
                await self._add_system_message(f"[bold cyan]{server_msg}[/bold cyan]")

                otp = await self._ask_input("Enter the verification code sent to your email:")
                if not otp:
                    await self._add_system_message("[yellow]No verification code entered. Sign-in cancelled.[/yellow]")
                    return

                spin = await self._start_status("Verifying code…")
                try:
                    v_ok, v_data, v_err = await asyncio.to_thread(client.login_verify, email, otp.strip())
                finally:
                    await self._stop_status(spin)

                if not v_ok:
                    await self._add_system_message(f"[bold red][ERROR][/bold red] {v_err}")
                    return

                token, user_info = _extract_token_and_user(v_data, default_email=email)
                if not token:
                    await self._add_system_message("[bold red][ERROR][/bold red] Server did not return a session token.")
                    return

                IdentityCredentialStore.save_credential(
                    token,
                    user=user_info,
                    expires_at=v_data.get("expires_at"),
                )
                uid = user_info.get("user_id") or "N/A"
                pub_id = user_info.get("public_id") or "N/A"
                await self._add_system_message(
                    f"[bold green]Welcome {email}.[/bold green]\n"
                    f"Your User Id is {uid}\n"
                    f"Your Public Id is {pub_id}"
                )
                return

        if "--signout" in args or "signout" in args:
            from phantombox.identity import run_identity_signout
            run_identity_signout(feedback_callback=lambda msg: self._call_later_threadsafe(self._add_system_message, msg))
            return

        if "--status" in args or "status" in args:
            from phantombox.identity import print_identity_status
            spin = await self._start_status("Checking session…")
            try:
                await asyncio.to_thread(
                    print_identity_status,
                    feedback_callback=lambda msg: self._call_later_threadsafe(self._add_system_message, msg),
                )
            finally:
                await self._stop_status(spin)
            return

        if not args:
            from phantombox.identity import (
                AuthClient,
                fetch_wallet_lines,
                get_live_identity_status,
            )
            from phantombox.identity_store import IdentityCredentialStore
            cred = IdentityCredentialStore.load_credential()

            spin = await self._start_status("Checking status…")
            try:
                live_info = await asyncio.to_thread(get_live_identity_status)
            finally:
                await self._stop_status(spin)

            if live_info:
                email_val = live_info.get("email") or "N/A"
                uid_val = live_info.get("user_id") or "N/A"
                pub_val = live_info.get("public_id") or "N/A"
                if cred and cred.get("token"):
                    wallet_lines = await asyncio.to_thread(
                        fetch_wallet_lines, AuthClient(), cred["token"]
                    )
                else:
                    wallet_lines = ""
                await self._add_system_message(
                    f"Current user name: [bold {self.user_color}]{self.user_name}[/bold {self.user_color}].\n"
                    f"Email: {email_val}\n"
                    f"Identity status: [bold green]Authenticated[/bold green]\n"
                    f"User Id: {uid_val}\n"
                    f"Public Id: {pub_val}"
                    f"{wallet_lines}\n"
                    f"Usage:\n"
                    f"  • /user --signin - Authenticate via terminal with PhantomBox Identity\n"
                    f"  • /user --signout - Revoke and clear identity credentials\n"
                    f"  • /user --status - View detailed identity status\n"
                    f"  • /user <name> | /user --color <color> | /user --global <name> | /user --global --reset"
                )
            else:
                await self._add_system_message(
                    f"Current user name: [bold {self.user_color}]{self.user_name}[/bold {self.user_color}].\n"
                    f"Identity status: [yellow]Not signed in[/yellow]\n"
                    f"Usage:\n"
                    f"  • /user --signin - Authenticate via terminal with PhantomBox Identity\n"
                    f"  • /user --signout - Revoke and clear identity credentials\n"
                    f"  • /user --status - View detailed identity status\n"
                    f"  • /user <name> | /user --color <color> | /user --global <name> | /user --global --reset"
                )
            return

        # Check for --color flag
        if "--color" in args:
            idx = args.index("--color")
            if idx + 1 < len(args):
                color_val = args[idx + 1]
                if color_val == "--reset":
                    default_c = DEFAULT_CONFIG["user_color"]
                    self.user_color = default_c
                    set_config_val("user_color", default_c)
                    await self._add_system_message(
                        f"User display name color reset to default: [bold {default_c}]{default_c}[/bold {default_c}]."
                    )
                    return
                try:
                    parsed = Color.parse(color_val)
                    c_hex = parsed.hex6
                    self.user_color = c_hex
                    set_config_val("user_color", c_hex)
                    await self._add_system_message(
                        f"User display name color set to: [bold {c_hex}]{color_val} ({c_hex})[/bold {c_hex}]."
                    )
                    return
                except Exception:
                    await self._add_system_message(
                        f"[red]Invalid color '{color_val}'.[/red] Examples: cyan, #00ffcc, green, magenta, orange."
                    )
                    return
            else:
                await self._add_system_message(
                    f"Current user name color: [bold {self.user_color}]{self.user_color}[/bold {self.user_color}]. Usage: /user --color <color>"
                )
                return

        if "--reset" in args:
            new_val = reset_config_val("user_name")
            self.user_name = new_val or "User"
            await self._add_system_message(
                f"User name reset to default: [bold]{self.user_name}[/bold] (saved globally)."
            )
            return

        if "--global" in args:
            clean_parts = [a for a in args if a != "--global"]
            new_name = " ".join(clean_parts).strip()
            if not new_name:
                await self._add_system_message("Usage: /user --global <name>")
                return
            self.user_name = new_name
            set_config_val("user_name", new_name)
            await self._add_system_message(
                f"User name permanently saved globally: [bold {self.user_color}]{self.user_name}[/bold {self.user_color}]."
            )
            return

        # Session-only change
        self.user_name = raw_arg
        await self._add_system_message(
            f"User name updated for this session: [bold {self.user_color}]{self.user_name}[/bold {self.user_color}]."
        )

    async def _handle_assistant_command(self, args: list[str], raw_arg: str) -> None:
        self._switch_to_chat()
        if not args:
            await self._add_system_message(
                f"Current assistant name: [bold {self.assistant_color}]{self.assistant_name}[/bold {self.assistant_color}].\n"
                f"Usage: /assistant <name> | /assistant --color <color> | /assistant --global <name> | /assistant --global --reset"
            )
            return

        # Check for --color flag
        if "--color" in args:
            idx = args.index("--color")
            if idx + 1 < len(args):
                color_val = args[idx + 1]
                if color_val == "--reset":
                    default_c = DEFAULT_CONFIG["assistant_color"]
                    self.assistant_color = default_c
                    set_config_val("assistant_color", default_c)
                    await self._add_system_message(
                        f"Assistant display name color reset to default: [bold {default_c}]{default_c}[/bold {default_c}]."
                    )
                    return
                try:
                    parsed = Color.parse(color_val)
                    c_hex = parsed.hex6
                    self.assistant_color = c_hex
                    set_config_val("assistant_color", c_hex)
                    await self._add_system_message(
                        f"Assistant display name color set to: [bold {c_hex}]{color_val} ({c_hex})[/bold {c_hex}]."
                    )
                    return
                except Exception:
                    await self._add_system_message(
                        f"[red]Invalid color '{color_val}'.[/red] Examples: cyan, #f97316, purple, green, yellow."
                    )
                    return
            else:
                await self._add_system_message(
                    f"Current assistant name color: [bold {self.assistant_color}]{self.assistant_color}[/bold {self.assistant_color}]. Usage: /assistant --color <color>"
                )
                return

        if "--reset" in args:
            new_val = reset_config_val("assistant_name")
            self.assistant_name = new_val or "Assistant"
            await self._add_system_message(
                f"Assistant name reset to default: [bold]{self.assistant_name}[/bold] (saved globally)."
            )
            return

        if "--global" in args:
            clean_parts = [a for a in args if a != "--global"]
            new_name = " ".join(clean_parts).strip()
            if not new_name:
                await self._add_system_message("Usage: /assistant --global <name>")
                return
            self.assistant_name = new_name
            set_config_val("assistant_name", new_name)
            await self._add_system_message(
                f"Assistant name permanently saved globally: [bold {self.assistant_color}]{self.assistant_name}[/bold {self.assistant_color}]."
            )
            return

        # Session-only change
        self.assistant_name = raw_arg
        await self._add_system_message(
            f"Assistant name updated for this session: [bold {self.assistant_color}]{self.assistant_name}[/bold {self.assistant_color}]."
        )

    async def _handle_color_command(self, args: list[str], raw_arg: str) -> None:
        self._switch_to_chat()
        if not args:
            await self._add_system_message(
                f"Current border color: [bold {self.theme_color}]{self.theme_color}[/bold {self.theme_color}].\n"
                f"Usage: /color <name_or_hex> (e.g. /color cyan, /color #10b981) or /color --reset"
            )
            return

        if "--reset" in args:
            default_color = DEFAULT_CONFIG["theme_color"]
            self.theme_color = default_color
            set_config_val("theme_color", default_color)
            self._apply_border_color(default_color)
            await self._add_system_message(
                f"Border color reset to default: [bold {default_color}]{default_color}[/bold {default_color}]."
            )
            return

        # Parse and validate requested color
        chosen = args[0]
        try:
            parsed = Color.parse(chosen)
            color_hex = parsed.hex6
            self.theme_color = color_hex
            set_config_val("theme_color", color_hex)
            self._apply_border_color(color_hex)
            await self._add_system_message(
                f"Border color changed to: [bold {color_hex}]{chosen} ({color_hex})[/bold {color_hex}]."
            )
        except Exception:
            await self._add_system_message(
                f"[red]Invalid color '{chosen}'.[/red] Examples: cyan, orange, green, magenta, #3b82f6, #10b981."
            )

    async def _handle_server_command(self, args: list[str], raw_arg: str) -> None:
        """Handle /server commands: start, close, scan, connect, config, user, users, sign-out, etc."""
        self._switch_to_chat()
        from phantombox.server import (
            start_server,
            stop_server,
            is_server_running,
            set_user,
            remove_user,
            list_users,
            list_pending_users,
            approve_user,
            deny_user,
            set_auth_mode,
            set_discoverable,
            is_discoverable,
            get_local_ip,
            get_server_config,
            discover_lan_servers,
            get_cloud_info,
            save_remote_server,
            list_remote_servers,
            remove_remote_server,
            AUTH_MODE_OPEN,
            AUTH_MODE_APPROVAL,
            AUTH_MODE_EMAIL,
        )

        if not args:
            # Display current server status & info
            running = is_server_running()
            cfg = get_server_config()
            port = cfg.get("port", 8443)
            local_ip = get_local_ip()
            users = list_users()
            disc = is_discoverable()
            auth_mode = cfg.get("auth_mode", AUTH_MODE_OPEN)

            status_str = f"[bold green]ONLINE[/bold green] (listening on http://{local_ip}:{port})" if running else "[bold yellow]OFFLINE[/bold yellow]"
            disc_str = "[green]ENABLED[/green]" if disc else "[red]DISABLED[/red]"
            mode_str = {
                AUTH_MODE_OPEN: "[green]open[/green] (instant signup, credentials saved immediately)",
                AUTH_MODE_APPROVAL: "[yellow]approval[/yellow] (new signups wait for your approval)",
                AUTH_MODE_EMAIL: "[green]email[/green] (requires email verification — a 6-digit code is sent before the account is created)",
            }.get(auth_mode, auth_mode)

            lines = [
                "[bold cyan]PhantomBox AI Server[/bold cyan]",
                f"• Status: {status_str}",
                f"• Local IP (Hotspot/LAN): [bold]{local_ip}[/bold] (Port: {port})",
                f"• Network Discovery Beacon: {disc_str}",
                f"• Signup auth mode: {mode_str}",
                f"• Approved users ({len(users)}): [bold]{', '.join(users.keys()) or '(none)'}[/bold]",
                f"• Pending signups ({len(list_pending_users())})",
            ]
            if self._is_remote_session():
                sess = self.remote_session or {}
                lines.append(f"• [bold magenta]Remote session:[/bold magenta] signed in as {sess.get('username')} @ {sess.get('host')}:{sess.get('port')} [dim](read-only)[/dim]")

            lines += [
                "\n[bold]Server Commands:[/bold]",
                "  • [cyan]/server start \\[port][/cyan] - Open server for network connections",
                "  • [cyan]/server close[/cyan] - Close and shutdown server",
                "  • [cyan]/server scan[/cyan] - Scan LAN/hotspot for other PhantomBox servers (shows device type)",
                "  • [cyan]/server scan --global[/cyan] - LAN scan + probe internet-reachable servers (saved remotes + own public IP)",
                "  • [cyan]/server --connect <host:port>[/cyan] - Connect to a server (interactive sign-in)",
                "  • [cyan]/server sign-out[/cyan] - End the remote session on this device",
                "  • [cyan]/server config[/cyan] - View or change signup auth mode (open|approval|email)",
                "  • [cyan]/server user <name> <password>[/cyan] - Create/update a user (host-side)",
                "  • [cyan]/server user rm <name>[/cyan] - Remove user (signature-enrolled users must be unenrolled first)",
                "  • [cyan]/server --signature[/cyan] - Server Integrity Signature: status, setup, enroll, unenroll",
                "  • [cyan]/server user --approvals[/cyan] - View & approve/deny pending signups",
                "  • [cyan]/server users[/cyan] - List approved users",
                "  • [cyan]/server discoverable <on|off>[/cyan] - Toggle phone discovery",
                "  • [cyan]/server remotes[/cyan] - List connected remote servers",
            ]
            await self._add_system_message("\n".join(lines))
            return

        subcmd = args[0].lower()

        # 1. /server start [--public-ip X.X.X.X] [--bind Y.Y.Y.Y] [port]
        if subcmd == "start":
            port = None
            public_ip = ""
            bind_host = ""
            for i in range(1, len(args)):
                if args[i] == "--public-ip" and i + 1 < len(args):
                    public_ip = args[i + 1]
                    i += 1
                elif args[i] == "--bind" and i + 1 < len(args):
                    bind_host = args[i + 1]
                    i += 1
                elif args[i].isdigit():
                    port = int(args[i])
            # start_server probes cloud metadata/STUN (blocking sockets) — keep
            # it off the UI event loop so the app never freezes while starting.
            # Default bind host to "0.0.0.0" so LAN / hotspot devices can reach it.
            bind = bind_host if bind_host else "0.0.0.0"
            success, msg = await asyncio.to_thread(
                start_server, port=port, public_ip=public_ip, host=bind
            )
            if success:
                # Print the server's own start message — on a VPS/cloud host it
                # contains the interactive instruction box (public URL, firewall,
                # security group, nginx+certbot, nohup), never a localhost IP.
                await self._add_system_message(msg)
            else:
                await self._add_system_message(f"[bold red]Failed to start server:[/bold red] {msg}")
            return

        # 2. /server close or /server stop
        if subcmd in ("close", "stop"):
            success, msg = stop_server()
            if success:
                await self._add_system_message("[bold yellow]Server closed.[/bold yellow] Incoming connections stopped.")
            else:
                await self._add_system_message(f"[yellow]{msg}[/yellow]")
            return

        # 2b. /server logs [-n 50]
        if subcmd in ("logs", "log"):
            from pathlib import Path
            from phantombox.server import get_server_log_path
            tail = 40
            if len(args) > 1 and args[1].isdigit():
                tail = int(args[1])
            log_file = Path(get_server_log_path())
            if not log_file.exists():
                await self._add_system_message(f"[dim]No server logs recorded yet at {log_file}.[/dim]")
                return
            lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            display_lines = lines[-tail:] if len(lines) > tail else lines
            out = [f"[bold cyan]Server Logs ({len(display_lines)} lines):[/bold cyan]"]
            for l in display_lines:
                if "[ERROR]" in l:
                    out.append(f"[red]{l}[/red]")
                elif "POST" in l or "GET" in l:
                    out.append(f"[green]{l}[/green]")
                else:
                    out.append(f"[dim]{l}[/dim]")
            await self._add_system_message("\n".join(out))
            return

        # 3. /server scan [--global] — interactive network scan + connect flow
        if subcmd in ("scan", "--discover", "discover", "-d"):
            global_scan = "--global" in [a.lower() for a in args[1:]] or "-g" in [a.lower() for a in args[1:]]
            await self._run_server_scan_flow(global_scan=global_scan)
            return

        # 4. /server sign-out
        if subcmd in ("sign-out", "signout", "logout"):
            if not self._is_remote_session():
                await self._add_system_message("You are not signed into any remote server.")
                return
            sess = self.remote_session or {}
            self.remote_session = None
            self._update_status_model()
            await self._add_system_message(
                f"[bold green]Signed out[/bold green] of {sess.get('host')}:{sess.get('port')} (user: {sess.get('username')}). "
                "This device is back to normal mode."
            )
            return

        # 5. /server config — host-side auth-mode setting
        if subcmd == "config":
            if len(args) > 1:
                mode = args[1].lower().strip()
                ok, msg = set_auth_mode(mode)
                color = "green" if ok else "red"
                await self._add_system_message(f"[{color}]{msg}[/{color}]")
                if ok:
                    desc = {
                        AUTH_MODE_OPEN: "New users pick Sign up -> enter login + password (+ confirm) and are saved immediately, then asked to Sign In.",
                        AUTH_MODE_APPROVAL: "New users pick Sign up -> credentials are stored in a pending queue. They can only sign in after you approve them with /server user --approvals.",
                        AUTH_MODE_EMAIL: "New users pick Sign up -> enter login + password + their regular email address (e.g. john@gmail.com). A 6-digit code is emailed to them (valid 10 minutes); entering the right code creates the account and signs them in automatically.",
                    }.get(mode, "")
                    if desc:
                        await self._add_system_message(f"[dim]{desc}[/dim]")
                return

            cfg = get_server_config()
            mode = cfg.get("auth_mode", AUTH_MODE_OPEN)
            pending = list_pending_users()
            lines = [
                "[bold cyan]Server Auth Configuration[/bold cyan]",
                f"• Signup auth mode: [bold]{mode}[/bold]",
                f"• Pending signups awaiting approval: [bold]{len(pending)}[/bold]",
                "\n[bold]Options:[/bold]",
                "  • [green]open[/green]      - Anyone can sign up and use the server immediately",
                "  • [yellow]approval[/yellow] - Signups wait for your approval (/server user --approvals)",
                "  • [green]email[/green]     - Email verification: signups enter username, password and email, then confirm a 6-digit code emailed to them (1/min, 5/hr, 30/day limits)",
                "\nUsage: [cyan]/server config <open|approval|email>[/cyan]",
            ]
            await self._add_system_message("\n".join(lines))
            return

        # 6. /server user ... (host-side account management)
        if subcmd == "user":
            if len(args) == 1:
                users = list_users()
                lines = [f"[bold cyan]Approved Users ({len(users)}):[/bold cyan]"]
                for u in users:
                    lines.append(f"  • [bold]{u}[/bold]")
                lines.append("\nUsage: /server user <name> <password>  |  /server user rm <name>  |  /server user --approvals")
                await self._add_system_message("\n".join(lines))
                return

            # /server user --approvals — view & manage pending signups
            if args[1].lower() in ("--approvals", "approvals", "pending"):
                pending = list_pending_users()
                if not pending:
                    await self._add_system_message("[green]No pending signups awaiting approval.[/green]")
                    return
                import time as _time
                lines = [f"[bold yellow]Pending Signups ({len(pending)}):[/bold yellow]"]
                for u, info in pending.items():
                    ts = info.get("requested_at", 0)
                    age = f" ({int((_time.time() - ts) // 60)} min ago)" if ts else ""
                    lines.append(f"  • [bold]{u}[/bold]{age}")
                lines.append("\nApprove with: [cyan]/server user approve <name>[/cyan]   Deny with: [cyan]/server user deny <name>[/cyan]")
                await self._add_system_message("\n".join(lines))
                return

            if args[1].lower() in ("approve", "deny") and len(args) > 2:
                target = args[2]
                if args[1].lower() == "approve":
                    if approve_user(target):
                        await self._add_system_message(f"[bold green]User '[bold]{target}[/bold]' approved.[/bold green] They can now sign in to your server.")
                    else:
                        await self._add_system_message(f"[red]No pending signup found for '{target}'.[/red]")
                else:
                    if deny_user(target):
                        await self._add_system_message(f"[bold yellow]Pending signup for '{target}' denied.[/bold yellow] They cannot sign in.")
                    else:
                        await self._add_system_message(f"[red]No pending signup found for '{target}'.[/red]")
                return

            if args[1].lower() in ("rm", "delete", "remove") and len(args) > 2:
                target_u = args[2]
                from phantombox.server import is_user_signature_enrolled
                if is_user_signature_enrolled(target_u):
                    await self._add_system_message(
                        f"[bold yellow]'{target_u}' is protected by the Server Integrity Signature.[/bold yellow]\n"
                        f"Unenroll it first with [cyan]/server --signature unenroll {target_u}[/cyan], "
                        "then delete the user again."
                    )
                    return
                if remove_user(target_u):
                    await self._add_system_message(f"User '[bold]{target_u}[/bold]' deleted from server.")
                else:
                    await self._add_system_message(f"User '[bold]{target_u}[/bold]' not found.")
                return

            if len(args) >= 3:
                u_name = args[1]
                u_pw = args[2]
                set_user(u_name, u_pw)
                await self._add_system_message(
                    f"[bold green]User saved successfully![/bold green]\n"
                    f"• Username: [bold]{u_name}[/bold]\n"
                    f"[dim](Host-created accounts are approved immediately; signup-mode rules apply only to self-service signups.)[/dim]"
                )
                return

            await self._add_system_message("Usage: [cyan]/server user <username> <password>[/cyan]  |  [cyan]/server user --approvals[/cyan]")
            return

        # 6b. /server --signature (host-side Server Integrity Signature)
        if subcmd == "--signature":
            await self._handle_server_signature_command(args[1:])
            return

        # 7. /server users
        if subcmd == "users":
            users = list_users()
            pending = list_pending_users()
            lines = [f"[bold cyan]Approved Users ({len(users)}):[/bold cyan]"]
            for u in users:
                lines.append(f"  • [bold]{u}[/bold]")
            if pending:
                lines.append(f"\n[bold yellow]Pending approvals ({len(pending)}):[/bold yellow] " + ", ".join(pending.keys()))
                lines.append("[dim]Review with /server user --approvals[/dim]")
            await self._add_system_message("\n".join(lines))
            return

        # 8. /server discoverable <on|off>
        if subcmd in ("discoverable", "discovery"):
            if len(args) > 1:
                opt = args[1].lower().strip()
                if opt in ("on", "true", "yes", "1", "enable"):
                    set_discoverable(True)
                    await self._add_system_message("Server discovery beacon: [bold green]ENABLED[/bold green]. Mobile devices on WiFi/Hotspot can auto-discover this server.")
                elif opt in ("off", "false", "no", "0", "disable"):
                    set_discoverable(False)
                    await self._add_system_message("Server discovery beacon: [bold red]DISABLED[/bold red]. Server is hidden from network broadcast.")
                else:
                    await self._add_system_message("Usage: /server discoverable <on|off>")
            else:
                cur = is_discoverable()
                await self._add_system_message(f"Server discovery is currently: {'[green]ON[/green]' if cur else '[red]OFF[/red]'}")
            return

        # 9. /server --connect <host[:port]> [username] [password]
        if subcmd in ("--connect", "-c", "connect"):
            await self._run_server_connect_flow(
                args[1] if len(args) > 1 else "",
                args[2] if len(args) > 2 else "",
                args[3] if len(args) > 3 else "",
            )
            return

        # 10. /server remotes
        if subcmd == "remotes":
            remotes = list_remote_servers()
            if not remotes:
                await self._add_system_message("No remote servers connected. Use [cyan]/server scan[/cyan] or [cyan]/server --connect <host:port>[/cyan]")
            else:
                lines = [f"[bold cyan]Connected Remote Servers ({len(remotes)}):[/bold cyan]"]
                for name, info in remotes.items():
                    cached = info.get("cached_models", [])
                    lines.append(f"  • [bold]{name}[/bold] ({info.get('url')}) - Models: {len(cached)}")
                await self._add_system_message("\n".join(lines))
            return

        await self._add_system_message(
            f"Unknown server subcommand '[bold]{subcmd}[/bold]'.\n"
            f"Options: [cyan]start, close, scan, --connect, sign-out, config, user, users, discoverable, remotes[/cyan]"
        )

    # ------------------------------------------------------------------
    # Remote-server connect / scan flows (interactive, prompt-box driven)
    # ------------------------------------------------------------------

    async def _probe_remote_info(self, host: str, port: int) -> Optional[Dict[str, Any]]:
        """GET /v1/info on a candidate host; None when unreachable."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"http://{host}:{port}/v1/info")
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("app") == "phantombox":
                        return data
        except Exception:
            pass
        return None

    async def _run_server_scan_flow(self, global_scan: bool = False) -> None:
        """'/server scan' — discover nearby PhantomBox servers and offer to connect.

        With --global: also probe servers reachable over the internet. Sources:
        • saved remote servers from config (probed by their public/advertised IP)
        • this box's own public IP (STUN/echo detected) when it is itself a VPS
        LAN-only sources are skipped in --global mode when they carry no public address.
        """
        import socket as _socket
        from phantombox.server import (
            discover_lan_servers,
            get_cloud_info,
            get_server_config,
            list_remote_servers,
        )

        spinner = await self._start_status("Scanning network…")
        try:
            # Discovery blocks on a UDP socket for the full timeout; a probe
            # that raises must still end with a result rather than leaving the
            # command (and its prompt) stuck.
            found = await asyncio.to_thread(discover_lan_servers, 2.0) or []
        except Exception:
            found = []
        finally:
            await self._stop_status(spinner)

        lines = []
        if global_scan:
            lines.append("[bold cyan]Global scan — LAN + internet (public ip:port)[/bold cyan]")
        else:
            lines.append("[bold cyan]LAN scan — WiFi/Hotspot network[/bold cyan]")

        if found:
            lines.append(f"[bold green]Found {len(found)} PhantomBox server(s) on this network:[/bold green]")
            for idx, s in enumerate(found, 1):
                dtype = s.get("device_type", "unknown")
                cloud_tag = f" [yellow]☁ {s.get('cloud')}[/yellow]" if s.get("is_cloud") and s.get("cloud") else (" [yellow]☁[/yellow]" if s.get("is_cloud") else "")
                lines.append(
                    f"  [{idx}] [bold]{s.get('server_name')}[/bold] — [cyan]{s.get('ip')}:{s.get('port')}[/cyan] "
                    f"[dim]({dtype})[/dim]"
                    f"{cloud_tag}"
                )
        else:
            lines.append(
                "[bold red]The preferred network is either not open or the entered IP is unreachable, please try again later[/bold red]\n"
                "[dim]Note: VPS/cloud servers are reachable over the internet by ip:port, not by LAN scan — use the manual address below.[/dim]"
            )

        # --- --global: probe internet-reachable servers -------------------
        global_found: list = []
        if global_scan:
            lan_addrs = {f"{s.get('ip')}:{s.get('port')}" for s in found}
            spin = await self._start_status("Probing internet-reachable servers…")
            try:
                # Sources: saved remotes (by their public/advertised IP) + our own public IP
                remotes = list_remote_servers()
                candidates: dict = {}
                for name, r in (remotes or {}).items():
                    ip = r.get("public_ip") or r.get("ip") or ""
                    port = r.get("port") or 8443
                    if ip and f"{ip}:{port}" not in lan_addrs:
                        candidates[f"{ip}:{port}"] = name
                # get_cloud_info probes metadata endpoints/STUN with blocking
                # sockets — must not run on the UI event loop or the app freezes.
                own_cloud = await asyncio.to_thread(get_cloud_info)
                if own_cloud.get("is_cloud") and own_cloud.get("public_ip"):
                    own_addr = f"{own_cloud['public_ip']}:{get_server_config().get('port', 8443)}"
                    if own_addr not in lan_addrs and own_addr not in candidates:
                        candidates[own_addr] = _socket.gethostname()
                async def _probe(hostport: str, name: str):
                    hp = hostport.split(":")
                    info = await self._probe_remote_info(hp[0], int(hp[1]) if hp[1].isdigit() else 8443)
                    return {"name": name, "hostport": hostport, "info": info} if info else None

                # Probe every candidate at once: sequentially, N dead remotes
                # each cost the full 5s timeout and the scan looked frozen.
                if candidates:
                    results = await asyncio.gather(
                        *(_probe(hp, nm) for hp, nm in candidates.items()),
                        return_exceptions=True,
                    )
                    global_found = [r for r in results if isinstance(r, dict)]
            finally:
                await self._stop_status(spin)
            if global_found:
                lines.append(f"\n[bold green]Internet-reachable server(s) ({len(global_found)}):[/bold green]")
                for idx, g in enumerate(global_found, 1):
                    lines.append(
                        f"  [G{idx}] [bold]{g['name']}[/bold] — [cyan]{g['hostport']}[/cyan] "
                        f"[dim]({g['info'].get('device_type')}, signup: {g['info'].get('signup_mode')})[/dim]"
                    )
            else:
                lines.append("\n[dim]No internet-reachable PhantomBox servers found (saved remotes or this box's public IP).[/dim]")

        lines.append("\nType the number to connect, [G#] for a global server, or press enter to cancel.")
        await self._add_system_message("\n".join(lines))

        # Ask again on an unrecognised answer instead of quietly ending the
        # flow: a bad entry used to print "cancelled" and leave the user
        # staring at results that could no longer be selected.
        while True:
            choice = await self._ask_input("Select a server (empty = cancel):")
            clean = (choice or "").strip()
            if not clean:
                await self._add_system_message("[dim]Scan cancelled.[/dim]")
                return
            low = clean.lower()
            if low in ("cancel", "exit", "q", "quit"):
                await self._add_system_message("[dim]Scan cancelled.[/dim]")
                return
            g_idx = low[1:] if low.startswith("g") else ""
            if global_scan and g_idx.isdigit() and 1 <= int(g_idx) <= len(global_found):
                await self._run_server_connect_flow(global_found[int(g_idx) - 1]["hostport"])
                return
            if clean.isdigit() and found and 1 <= int(clean) <= len(found):
                target = found[int(clean) - 1]
                await self._run_server_connect_flow(f"{target.get('ip')}:{target.get('port')}")
                return
            # Not an index: accept a manual host[:port] so results (or a VPS
            # address that discovery cannot see) can always be reached.
            if ("." in clean or ":" in clean) and _HOSTPORT_RE.match(clean) and not clean.isdigit():
                await self._run_server_connect_flow(clean)
                return
            options = []
            if found:
                options.append(f"1-{len(found)}")
            if global_scan and global_found:
                options.append(f"G1-G{len(global_found)}")
            hint = f" ({', '.join(options)})" if options else ""
            await self._add_system_message(
                f"[yellow]'{clean}' is not in the list.[/yellow] Type a number{hint}, "
                f"a host[:port], or press enter to cancel."
            )

    async def _run_server_connect_flow(self, hostport: str, preset_user: str = "", preset_pass: str = "") -> None:
        """Interactive connect: probe host -> menu (Sign In / Help / Exit) -> auth -> session."""
        target = (hostport or "").replace("http://", "").replace("https://", "").strip()
        if not target:
            # No target given: show live scan results so the user can pick one
            await self._add_system_message("Specify a host, or run [cyan]/server scan[/cyan] to find servers on this network.")
            return
        if ":" in target:
            host, port_str = target.split(":", 1)
            port = int(port_str) if port_str.isdigit() else 8443
        else:
            host, port = target, 8443

        spinner = await self._start_status(f"Connecting to {host}:{port}…")
        try:
            info = await self._probe_remote_info(host, port)
        finally:
            await self._stop_status(spinner)

        if info is None:
            await self._add_system_message(
                "[bold red]The preferred network is either not open or the entered IP is unreachable, please try again later[/bold red]"
            )
            return

        # Connection is open: show the connect menu
        signup_mode = info.get("signup_mode", "open")
        device_type = info.get("device_type", "unknown")
        is_cloud = info.get("is_cloud", False)
        cloud_note = (
            "\n[bold yellow]VPS/cloud server[/bold yellow] — this box is reachable over the internet by its public ip:port, not just on LAN."
            if is_cloud else ""
        )
        await self._add_system_message(
            f"[bold green]Connected to[/bold green] [bold]{info.get('name', host)}[/bold] [dim]({device_type}, signup: {signup_mode})[/dim]"
            f"{cloud_note}\n"
            f"Host: [cyan]{info.get('ip', host)}:{info.get('port', port)}[/cyan]\n\n"
            "[bold]Options:[/bold]\n"
            "  1. Sign In\n"
            "  2. Help\n"
            "  3. Exit\n"
            f"\n[dim]Server IP: {info.get('ip', host)}  •  Port: {info.get('port', port)}[/dim]"
        )
        choice = await self._ask_input("Choose an option (1/2/3):", default="3")

        if choice == "2":
            await self._add_system_message(
                "[bold cyan]Remote connection help[/bold cyan]\n"
                "• Sign In — use an account that already exists on the host server.\n"
                "• New users: pick Sign Up inside the Sign In flow; the host's signup rules decide what happens next.\n"
                "• While connected you can chat with the host's models and search routes — everything else is read-only.\n"
                "• Leave the session any time with [cyan]/server sign-out[/cyan]."
            )
            return
        if choice != "1":
            await self._add_system_message("[dim]Connect cancelled.[/dim]")
            return

        # --- Sign In branch: Saved user vs New user ---
        await self._add_system_message(
            "[bold]Sign In:[/bold]\n"
            "  1. Saved User\n"
            "  2. New user"
        )
        sub = await self._ask_input("Choose (1/2):", default="1")

        if sub == "2":
            await self._run_remote_signup_flow(host, port, signup_mode)
            return

        # Saved user: username then password, retried on failure
        username = preset_user or await self._ask_input("Username:")
        if not username:
            await self._add_system_message("[dim]Sign-in cancelled.[/dim]")
            return
        password = preset_pass or await self._ask_input("Password:")
        if not password:
            await self._add_system_message("[dim]Sign-in cancelled.[/dim]")
            return
        await self._remote_sign_in(host, port, username, password)

    async def _remote_sign_in(self, host: str, port: int, username: str, password: str) -> None:
        """Authenticate against the host and activate the read-only remote session."""
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(
                    f"http://{host}:{port}/v1/auth/login",
                    json={"username": username, "password": password},
                )
        except Exception as exc:
            await self._add_system_message(
                f"[bold red]The preferred network is either not open or the entered IP is unreachable, please try again later[/bold red]\n[dim]({exc})[/dim]"
            )
            return

        if resp.status_code == 403:
            await self._add_system_message(
                "[bold yellow]Your credentials are still awaiting pending approval. Please contact the network host.[/bold yellow]"
            )
            return
        if resp.status_code == 401:
            await self._add_system_message("[bold red]Incorrect username or password.[/bold red] Please try again with /server --connect.")
            return
        if resp.status_code != 200:
            await self._add_system_message(f"[bold red]Sign-in failed (HTTP {resp.status_code}):[/bold red] {resp.text[:200]}")
            return

        data = resp.json()
        token = data.get("token", "")
        if not token:
            await self._add_system_message("[bold red]Sign-in failed:[/bold red] the server did not return a session token.")
            return

        self.remote_session = {
            "host": host,
            "port": port,
            "username": data.get("username", username),
            "url": f"http://{host}:{port}",
            "token": token,
        }
        self._update_status_model()
        await self._add_system_message(
            f"[bold green]Connection established![/bold green] Signed in as [bold]{data.get('username', username)}[/bold] "
            f"on [cyan]{host}:{port}[/cyan].\n"
            "[dim]Remote mode: you can chat with the host's models and search routes. Settings and provider "
            "commands are locked — use /server sign-out to leave."
        )

    async def _activate_remote_session(self, host: str, port: int, data: dict) -> None:
        """Activate the remote session from an authentication payload containing a bearer token."""
        token = data.get("token", "")
        if not token:
            await self._add_system_message("[bold red]Sign-in failed:[/bold red] the server did not return a session token.")
            return
        self.remote_session = {
            "host": host,
            "port": port,
            "username": data.get("username", ""),
            "url": f"http://{host}:{port}",
            "token": token,
        }
        self._update_status_model()
        await self._add_system_message(
            f"[bold green]Connection established![/bold green] Signed in as [bold]{data.get('username', '')}[/bold] "
            f"on [cyan]{host}:{port}[/cyan].\n"
            "[dim]Remote mode: you can chat with the host's models and search routes. Settings and provider "
            "commands are locked — use /server sign-out to leave."
        )

    async def _run_remote_signup_flow(self, host: str, port: int, signup_mode: str) -> None:
        """'New user' -> Sign up: collect credentials, then apply the host's auth mode."""
        await self._add_system_message("[bold]Sign up[/bold] — create an account on the host server")
        username = await self._ask_input("New login:")
        if not username:
            await self._add_system_message("[dim]Sign up cancelled.[/dim]")
            return
        password = await self._ask_input("New password:")
        if not password:
            await self._add_system_message("[dim]Sign up cancelled.[/dim]")
            return
        confirm = await self._ask_input("Confirm password:")
        if confirm != password:
            await self._add_system_message("[bold red]Passwords do not match. Sign up cancelled.[/bold red]")
            return

        # Email mode additionally asks for the email credential and verifies
        # it with a 6-digit code before the account is created.
        email = ""
        if signup_mode == "email":
            await self._add_system_message(
                "[dim]A 6-digit verification code will be sent to your email address.\n"
                "The code is valid for 10 minutes.[/dim]"
            )
            email = await self._ask_input("Email:")
            if not email:
                await self._add_system_message("[dim]Sign up cancelled.[/dim]")
                return

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    f"http://{host}:{port}/v1/auth/signup",
                    json={"username": username, "password": password,
                          "password_confirm": confirm, "email": email},
                )
        except Exception as exc:
            await self._add_system_message(
                f"[bold red]The preferred network is either not open or the entered IP is unreachable, please try again later[/bold red]\n[dim]({exc})[/dim]"
            )
            return

        if resp.status_code == 422:
            await self._add_system_message(f"[bold red]{resp.json().get('message', 'Invalid email format.')}[/bold red]")
            return
        if resp.status_code == 429:
            await self._add_system_message(f"[bold yellow]{resp.json().get('message', 'Too many requests. Try again later.')}[/bold yellow]")
            return
        if resp.status_code == 502:
            await self._add_system_message(f"[bold red]{resp.json().get('message', 'Email delivery failed.')}[/bold red]")
            return
        if resp.status_code == 409:
            await self._add_system_message(f"[bold red]{resp.json().get('message', 'Username already taken.')}[/bold red]")
            return

        if resp.status_code == 200 and signup_mode == "email":
            data = resp.json()
            await self._add_system_message(
                f"[bold green]{data.get('message', 'Verification code sent.')}[/bold green]\n"
                "[dim]Enter the 6-digit code from your email (valid for 10 minutes).[/dim]"
            )
            code = await self._ask_input("Verification code:")
            if not code:
                await self._add_system_message("[dim]Verification cancelled. Start signup again to receive a new code.[/dim]")
                return
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    vresp = await client.post(
                        f"http://{host}:{port}/v1/auth/email/verify",
                        json={"username": username, "code": code.strip()},
                    )
            except Exception as exc:
                await self._add_system_message(
                    f"[bold red]The preferred network is either not open or the entered IP is unreachable, please try again later[/bold red]\n[dim]({exc})[/dim]"
                )
                return
            if vresp.status_code == 200:
                vdata = vresp.json()
                await self._add_system_message("[bold green]Email verified.[/bold green]")
                await self._activate_remote_session(host, port, vdata)
                return
            vdata = vresp.json()
            await self._add_system_message(
                f"[bold red]{vdata.get('message', 'Verification failed.')}[/bold red]"
            )
            return

        if resp.status_code == 202:
            await self._add_system_message(
                "[yellow]Your request has been sent to the network host for approval. Please try logging in later. "
                "If you still can't log in, refer to the error message and contact the network host.[/yellow]"
            )
            return
        if resp.status_code == 201:
            await self._add_system_message(
                "[bold green]Account created successfully! You can now log in[/bold green]\n"
                "[dim]Choose 'Sign In' to continue.[/dim]"
            )
            # Straight into sign-in with the just-created credentials
            username2 = await self._ask_input("Username:", default=username)
            pw2 = await self._ask_input("Password:")
            if pw2:
                await self._remote_sign_in(host, port, username2, pw2)
            return
        await self._add_system_message(f"[bold red]Sign up failed (HTTP {resp.status_code}):[/bold red] {resp.text[:200]}")

    async def _handle_server_signature_command(self, args: list[str]) -> None:
        """Handle /server --signature [setup | enroll | unenroll <name> | status]."""
        self._switch_to_chat()
        from phantombox.server import (
            create_signature,
            enroll_signature_user,
            unenroll_signature_user,
            signature_status,
            verify_signature_password,
            list_users,
            get_user_signature,
        )

        sub = args[0].lower().strip() if args else ""
        import time as _time

        # --- status / no-arg: first run walks into setup; on return the user
        # must enter the password they registered to confirm identity ---
        if sub in ("", "status"):
            st = signature_status()
            if not st["exists"]:
                await self._add_system_message(
                    "[bold cyan]PhantomBox Server Integrity Signature[/bold cyan]\n"
                    "[red]No signature is set up on this server yet.[/red]"
                )
                create = await self._confirm_yes_no(
                    "Create one now? You will choose a password that gates enrollment and app sign-in. (y/n)"
                )
                if create:
                    await self._run_signature_setup()
                else:
                    await self._add_system_message(
                        "[dim]Cancelled.[/dim] You can set it up later with [cyan]/server --signature setup[/cyan]."
                    )
                return
            lines = ["[bold cyan]PhantomBox Server Integrity Signature[/bold cyan]"]
            created = int(st.get("created_at") or 0)
            age = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(created)) if created else "unknown"
            lines.append(f"• Status: [green]Active[/green] (created {age})")
            lines.append(f"• Enrolled devices/users: [bold]{st['enrolled_count']}[/bold]")
            for u in st["enrolled_users"]:
                lines.append(f"  - [bold]{u}[/bold]")
            # Returning user: verify the password they registered on first setup.
            pw = await self._ask_input("Signature password (to confirm your identity):")
            if not pw:
                await self._add_system_message("[dim]Signature status check cancelled.[/dim]")
                return
            if verify_signature_password(pw):
                lines.append("\n[green]Signature password verified. You have admin rights over this signature.[/green]")
            else:
                lines.append("\n[bold red]Incorrect signature password.[/bold red] Status shown, but admin actions will be rejected.")
            await self._add_system_message("\n".join(lines))
            return

        # --- setup: create the digital signature (first run asks to create a password) ---
        if sub == "setup":
            await self._run_signature_setup()
            return

        # --- enroll: list registered users, pick one to grant the handshake ---
        if sub == "enroll":
            st = signature_status()
            if not st["exists"]:
                await self._add_system_message(
                    "[bold red]No signature exists yet.[/bold red] Run [cyan]/server --signature setup[/cyan] first."
                )
                return
            users = list_users()
            if not users:
                await self._add_system_message(
                    "[yellow]No registered users on this server.[/yellow] Create one with [cyan]/server user <name> <password>[/cyan]."
                )
                return
            lines = [f"[bold cyan]Registered users ({len(users)}):[/bold cyan]"]
            enrolled = set(st["enrolled_users"])
            for i, u in enumerate(users, 1):
                tag = " [green](enrolled)[/green]" if u in enrolled else ""
                lines.append(f"  [{i}] [bold]{u}[/bold]{tag}")
            lines.append("\nType the number of the user to grant the signature handshake, or press enter to cancel.")
            await self._add_system_message("\n".join(lines))
            choice = await self._ask_input("Select a user to enroll (empty = cancel):")
            clean = (choice or "").strip()
            if not clean.isdigit() or not (1 <= int(clean) <= len(users)):
                await self._add_system_message("[dim]Enroll cancelled.[/dim]")
                return
            target = list(users.keys())[int(clean) - 1]
            if target in enrolled:
                await self._add_system_message(f"[yellow]'{target}' is already enrolled.[/yellow]")
                return
            pw = await self._ask_input("Signature password:")
            if not pw:
                await self._add_system_message("[dim]Enroll cancelled.[/dim]")
                return
            ok, msg = enroll_signature_user(target, pw)
            if ok:
                # Give the host the handshake string the app will present at sign-in.
                _, handshake = get_user_signature(target, pw)
                await self._add_system_message(
                    f"[green]{msg}\nSignature handshake for '{target}':[/green] [bold]{handshake}[/bold]\n"
                    "[dim]Paste this exact string in the app when signing in with signature verification."
                    " Keep it secret — anyone holding it can sign in as this user (only while the server runs).[/dim]"
                )
            else:
                await self._add_system_message(f"[red]{msg}[/red]")
            return

        # --- unenroll: remove the handshake (required before user deletion) ---
        if sub in ("unenroll", "revoke"):
            if len(args) < 2:
                st = signature_status()
                if not st["enrolled_users"]:
                    await self._add_system_message("[yellow]No users are enrolled in the signature.[/yellow]")
                else:
                    await self._add_system_message(
                        "Enrolled users: " + ", ".join(f"[bold]{u}[/bold]" for u in st["enrolled_users"]) +
                        "\nUsage: [cyan]/server --signature unenroll <name>[/cyan]"
                    )
                return
            target = args[1]
            pw = await self._ask_input("Signature password:")
            if not pw:
                await self._add_system_message("[dim]Unenroll cancelled.[/dim]")
                return
            ok, msg = unenroll_signature_user(target, pw)
            color = "green" if ok else "red"
            await self._add_system_message(f"[{color}]{msg}[/{color}]")
            return

        # --- show: re-display the handshake string for an enrolled user ---
        if sub == "show":
            if len(args) < 2:
                st = signature_status()
                if not st["enrolled_users"]:
                    await self._add_system_message("[yellow]No users are enrolled in the signature.[/yellow]")
                else:
                    await self._add_system_message(
                        "Enrolled users: " + ", ".join(f"[bold]{u}[/bold]" for u in st["enrolled_users"]) +
                        "\nUsage: [cyan]/server --signature show <name>[/cyan]"
                    )
                return
            target = args[1]
            pw = await self._ask_input("Signature password:")
            if not pw:
                await self._add_system_message("[dim]Cancelled.[/dim]")
                return
            ok, handshake = get_user_signature(target, pw)
            if ok:
                await self._add_system_message(
                    f"[green]Signature handshake for '{target}':[/green] [bold]{handshake}[/bold]\n"
                    "[dim]Paste this exact string in the app during signature sign-in.[/dim]"
                )
            else:
                await self._add_system_message(f"[red]{handshake}[/red]")
            return

        await self._add_system_message(
            "[bold]Server Integrity Signature usage:[/bold]\n"
            "  • [cyan]/server --signature[/cyan] — show status (password check on return)\n"
            "  • [cyan]/server --signature setup[/cyan] — create the signature & password\n"
            "  • [cyan]/server --signature enroll[/cyan] — pick a registered user to enroll\n"
            "  • [cyan]/server --signature unenroll <name>[/cyan] — remove the handshake (needed before deleting the user)"
            "  • [cyan]/server --signature show <name>[/cyan] — re-display the handshake string for the app"
        )

    async def _run_signature_setup(self) -> None:
        """Shared setup flow: create the signature password (asked once, confirmed, saved)."""
        from phantombox.server import create_signature, signature_status
        if signature_status()["exists"]:
            await self._add_system_message(
                "[yellow]A signature already exists on this server.[/yellow] "
                "Unenroll all users first with [cyan]/server --signature unenroll <name>[/cyan] before creating a new one."
            )
            return
        await self._add_system_message(
            "[bold]Create your Server Integrity Signature[/bold]\n"
            "[dim]This password gates enrollment and app sign-in. It must be at least 8 characters. "
            "You will need it again to enroll, unenroll and verify signature logins. Press Esc to cancel at any prompt.[/dim]"
        )
        pw = await self._ask_input("Create signature password:")
        if not pw:
            await self._add_system_message("[dim]Signature setup cancelled.[/dim]")
            return
        if len(pw) < 8:
            await self._add_system_message(
                "[bold red]Password must be at least 8 characters. Signature setup cancelled — run [cyan]/server --signature setup[/cyan] to try again.[/bold red]"
            )
            return
        confirm = await self._ask_input("Confirm password:")
        if confirm != pw:
            await self._add_system_message("[bold red]Passwords do not match. Signature setup cancelled.[/bold red]")
            return
        ok, msg = create_signature(pw)
        color = "green" if ok else "red"
        await self._add_system_message(f"[{color}]{msg}[/{color}]")

    async def _handle_subagents_command(self, args: list[str], raw_arg: str) -> None:
        """Handle /subagents commands (help, setup, scripts, --list, rm, --global auto, auto)."""
        self._switch_to_chat()
        from phantombox.subagents import (
            register_subagent,
            remove_subagent,
            list_subagents,
            get_subagent,
            set_global_auto,
            get_global_auto,
            AVAILABLE_SCRIPTS,
        )

        if not args or args[0].lower() in ("--help", "-h", "help"):
            help_lines = [
                "[bold cyan]PhantomBox Subagents Command Guide[/bold cyan]",
                "• [cyan]/subagents[/cyan] or [cyan]/subagents --help[/cyan] - Show this command reference",
                "• [cyan]/subagents setup <nickname> <model> \\[role][/cyan] - Register a subagent (local or cloud model)",
                "• [cyan]/subagents scripts[/cyan] - View built-in automation scripts (suggestions, web_assistant, code_reviewer...)",
                "• [cyan]/subagents scripts <nickname> <script1,script2>[/cyan] - Assign scripts to a subagent",
                "• [cyan]/subagents --list[/cyan] (or [cyan]/subagents list[/cyan]) - Show all registered subagents",
                "• [cyan]/subagents rm <nickname>[/cyan] - Delete a subagent",
                "• [cyan]/subagents --global auto <nickname>[/cyan] - Automatically assign subagent when starting chat",
                "• [cyan]/subagents --global auto off[/cyan] - Turn off global auto subagent",
                "• [cyan]/subagents auto <nickname>[/cyan] - Assign helper subagent to current chat session",
                "• [cyan]/subagents auto off[/cyan] - Remove helper subagent from current chat session",
                "\n[dim]Note: Active models can also autonomously invoke subagents via the `call_subagent` tool.[/dim]",
            ]
            await self._add_system_message("\n".join(help_lines))
            return

        subcmd = args[0].lower()

        # 1. /subagents --list or /subagents list
        if subcmd in ("--list", "-l", "list"):
            agents = list_subagents()
            if not agents:
                await self._add_system_message(
                    "No subagents registered yet.\n"
                    "Create one using: [cyan]/subagents setup <nickname> <model> \\[role][/cyan]"
                )
                return

            g_auto, g_nick = get_global_auto()
            lines = [f"[bold cyan]Registered Subagents ({len(agents)}):[/bold cyan]"]
            for nick, info in agents.items():
                is_sess = " [green][SESSION ACTIVE][/green]" if self.session_subagent == nick else ""
                is_glob = " [yellow][GLOBAL AUTO][/yellow]" if g_auto and g_nick == nick else ""
                scripts_str = ", ".join(info.get("scripts", [])) if info.get("scripts") else "none"
                lines.append(
                    f"  • [bold]{nick}[/bold] -> model: [cyan]{info.get('model')}[/cyan] ({info.get('role', 'Helper')}){is_sess}{is_glob}\n"
                    f"    Scripts: [dim]{scripts_str}[/dim]"
                )
            await self._add_system_message("\n".join(lines))
            return

        # 2. /subagents setup <nickname> <model> [role]
        if subcmd == "setup":
            if len(args) < 3:
                await self._add_system_message(
                    "Usage: [cyan]/subagents setup <nickname> <model> \\[role][/cyan]\n"
                    "Example: [dim]/subagents setup reviewer qwen2.5-coder-7b 'Code Auditor'[/dim]\n"
                    "Example: [dim]/subagents setup researcher openrouter/deepseek-r1 'Web Researcher'[/dim]"
                )
                return

            nick = args[1]
            model = args[2]
            role = " ".join(args[3:]) if len(args) > 3 else "Assistant Helper"

            # Guard: phantombox/subagents must NOT be set up through /subagents setup.
            # /subagents is already tailored for provisioning subagents — selecting
            # 'phantombox/subagents' as a subagent's model would recurse (the router
            # would spawn subagents inside a subagent). Users who want automatic
            # model discovery should switch to 'phantombox/router' as their model instead.
            clean_model = model.strip().lower()
            if "phantombox/subagents" in clean_model or clean_model in ("subagents", "phantombox:subagents", "phantombox/subagents"):
                await self._add_system_message(
                    "[bold red]Not allowed:[/bold red] A subagent cannot use 'phantombox/subagents' as its model "
                    "(that would create subagents inside subagents).\n"
                    "• Use a concrete model instead, e.g. [cyan]/subagents setup helper qwen2.5-coder-7b[/cyan]\n"
                    "• If you want automatic discovery of available model responses, switch your main model to "
                    "[cyan]phantombox/router[/cyan] — it is tailored for that purpose."
                )
                return

            ok, msg = register_subagent(nick, model, role=role)
            if ok:
                self._sync_system_prompt()
                await self._add_system_message(
                    f"[bold green]Subagent registered successfully![/bold green]\n"
                    f"• Nickname: [bold]{nick}[/bold]\n"
                    f"• Model: [cyan]{model}[/cyan]\n"
                    f"• Role: {role}\n"
                    f"You or the active model can now call this subagent, or run [cyan]/subagents auto {nick}[/cyan] to attach it."
                )
            else:
                await self._add_system_message(f"[bold red]Failed to register subagent:[/bold red] {msg}")
            return

        # 3. /subagents scripts
        if subcmd == "scripts":
            if len(args) == 1:
                lines = ["[bold cyan]Available Subagent Automation Scripts:[/bold cyan]"]
                for s_id, s_info in AVAILABLE_SCRIPTS.items():
                    lines.append(f"  • [bold]{s_id}[/bold]: {s_info['name']}\n    [dim]{s_info['description']}[/dim]")
                lines.append("\nAssign to subagent using: [cyan]/subagents scripts <nickname> <script1,script2>[/cyan]")
                await self._add_system_message("\n".join(lines))
                return

            nick = args[1].lower()
            agent = get_subagent(nick)
            if not agent:
                await self._add_system_message(f"[red]Subagent '{nick}' not found.[/red] Check with /subagents --list.")
                return

            if len(args) > 2:
                script_list = [s.strip().lower() for s in args[2].split(",") if s.strip()]
                register_subagent(nick, agent["model"], role=agent.get("role", "Helper"), scripts=script_list)
                await self._add_system_message(
                    f"Updated scripts for subagent '[bold]{nick}[/bold]': {', '.join(script_list) if script_list else 'none'}"
                )
                return

            cur_scripts = agent.get("scripts", [])
            await self._add_system_message(
                f"Subagent '[bold]{nick}[/bold]' active scripts: {', '.join(cur_scripts) if cur_scripts else 'none'}\n"
                f"Update with: [cyan]/subagents scripts {nick} suggestions,web_assistant[/cyan]"
            )
            return

        # 4. /subagents rm <nickname>
        if subcmd in ("rm", "delete", "remove"):
            if len(args) < 2:
                await self._add_system_message("Usage: [cyan]/subagents rm <nickname>[/cyan]")
                return
            nick = args[1].lower()
            ok, msg = remove_subagent(nick)
            if self.session_subagent == nick:
                self.session_subagent = None
            if ok:
                self._sync_system_prompt()
                await self._add_system_message(f"[bold yellow]{msg}[/bold yellow]")
            else:
                await self._add_system_message(f"[red]{msg}[/red]")
            return

        # 5. /subagents --global auto [nickname|off]
        if subcmd == "--global":
            if len(args) >= 3 and args[1].lower() == "auto":
                target_val = args[2].lower()
                if target_val in ("off", "false", "0", "disable"):
                    set_global_auto(False)
                    await self._add_system_message("Global auto-subagent disabled.")
                else:
                    ok, msg = set_global_auto(True, target_val)
                    if ok:
                        await self._add_system_message(f"[bold green]{msg}[/bold green]")
                    else:
                        await self._add_system_message(f"[red]{msg}[/red]")
                return
            await self._add_system_message("Usage: [cyan]/subagents --global auto <nickname>[/cyan] or [cyan]/subagents --global auto off[/cyan]")
            return

        # 6. /subagents auto [nickname|off]
        if subcmd == "auto":
            if len(args) > 1:
                opt = args[1].lower()
                if opt in ("off", "none", "clear", "disable"):
                    self.session_subagent = None
                    await self._add_system_message("Session helper subagent removed.")
                    return
                agent = get_subagent(opt)
                if not agent:
                    await self._add_system_message(f"[red]Subagent '{opt}' not found.[/red] Set it up first using /subagents setup.")
                    return
                self.session_subagent = opt
                await self._add_system_message(
                    f"Subagent [bold cyan]{opt}[/bold cyan] ({agent.get('role', 'Helper')}) is now actively assisting this session!"
                )
                return
            else:
                if self.session_subagent:
                    await self._add_system_message(f"Current active session subagent: [bold cyan]{self.session_subagent}[/bold cyan]")
                else:
                    await self._add_system_message("No subagent currently attached to this session. Attach one with [cyan]/subagents auto <nickname>[/cyan]")
                return

        await self._add_system_message(
            f"Unknown subagents subcommand '{subcmd}'. Type [cyan]/subagents --help[/cyan] for available commands."
        )

    async def _send_route_status(self, mode_name: str, active: bool, on_desc: str, off_desc: str) -> None:
        """Report the ON/OFF state of a single routing mode."""
        suffix = self._get_router_mode_suffix()
        tag = f"phantombox/routes{suffix}"
        state = "[bold green]ON[/bold green]" if active else "[bold red]OFF[/bold red]"
        desc = on_desc if active else off_desc
        await self._add_system_message(
            f"[bold cyan]Route Mode:[/bold cyan] {mode_name} — {state}\n"
            f"{desc}\n"
            f"Prompt tag shows: [bold]{tag}[/bold]"
        )

    async def _handle_phantombox_command(self, args: list[str], raw_arg: str) -> None:
        """Handle /phantombox commands (/phantombox --router, --routes, etc.)."""
        self._switch_to_chat()
        from phantombox.router import (
            get_router_config,
            save_router_config,
            get_verified_models,
            clear_router_history,
        )

        # ---- /phantombox --routes : scan every cloud model once, keep only 200 OK routes ----
        if args and args[0].lower() in ("--routes", "-rt", "routes"):
            from phantombox.router import (
                scan_all_routes,
                exclude_route,
                include_route,
                set_shuffle_mode,
                is_shuffle_mode,
                set_overdrive_model,
                clear_overdrive_model,
                get_overdrive_model,
                set_provider_filter,
                clear_provider_filter,
                get_provider_filter,
                get_excluded_models,
            )

            rest = [a.lower() for a in args[1:]]
            sub = rest[0] if rest else ""

            # Validate the subcommand up front. Previously anything unrecognised
            # (e.g. `--routes bogus`) fell through to a full route scan, which
            # looked like the argument had been accepted.
            _VALID_ROUTE_SUBS = {
                "", "--status", "status", "--rescan", "rescan", "refresh", "--all", "all",
                "exclude", "include", "excluded", "exclusions", "shuffle", "overdrive",
                "provider", "providers",
            }
            if sub and sub not in _VALID_ROUTE_SUBS and not sub.startswith("--"):
                await self._add_system_message(
                    f"[yellow]Unknown argument '{sub}'.[/yellow] Valid: "
                    "[cyan]--status | rescan [provider] | exclude <model> | include <model> | "
                    "shuffle [on|off|--status] | overdrive <model|off|--status> | "
                    "provider <name|off|--list|--status>[/cyan]"
                )
                return

            # ---- aggregate --status : every routing mode at once ----
            if sub == "--status" or sub == "status":
                from phantombox.router import get_overdrive_model as _god, get_provider_filter as _gpf, is_shuffle_mode as _ism, get_excluded_models as _gem
                od = _god()
                pf = _gpf()
                sh = _ism()
                ex = _gem()
                tag = f"phantombox/routes{self._get_router_mode_suffix()}"
                lines = [
                    "[bold cyan]PhantomBox Route Mode Status[/bold cyan]",
                    f"• Prompt tag: [bold]{tag}[/bold]",
                    f"• Shuffle: {'[bold green]ON[/bold green]' if sh else '[dim]off[/dim]'}",
                    f"• Overdrive: {'[bold green]ON[/bold green] (' + od + ')' if od else '[dim]off[/dim]'}",
                    f"• Provider filter: {'[bold green]ON[/bold green] (' + pf + ')' if pf else '[dim]off[/dim]'}",
                    f"• Excluded routes: {'[bold yellow]' + str(len(ex)) + '[/bold yellow]' if ex else '[dim]none[/dim]'}",
                    "\n[dim]Toggle with /phantombox --routes shuffle|overdrive <model>|provider <name>, each accepts off / --status.[/dim]",
                ]
                if ex:
                    lines += [f"    - {e}" for e in ex]
                await self._add_system_message("\n".join(lines))
                return

            # ---- exclude --status / include --status ----
            if sub in ("exclude", "include") and len(rest) > 1 and rest[1] in ("--status", "status"):
                excluded = get_excluded_models()
                if excluded:
                    lines = [f"[bold cyan]Excluded routes ({len(excluded)}):[/bold cyan]"]
                    lines += [f"  • {e}" for e in excluded]
                    await self._add_system_message("\n".join(lines))
                else:
                    await self._add_system_message("No routes are excluded — all verified routes are active.")
                return

            # ---- exclude <model> ----
            if sub == "exclude":
                if len(args) < 3:
                    await self._add_system_message(
                        "[yellow]A model is required.[/yellow] Usage: "
                        "[cyan]/phantombox --routes exclude <model>[/cyan] "
                        "(or [cyan]exclude --status[/cyan] to list current exclusions)."
                    )
                    return
                ok, msg = exclude_route(args[2])
                self._update_status_model()
                style = "green" if ok else "yellow"
                await self._add_system_message(f"[{style}]{msg}[/{style}]")
                return

            # ---- include <model> (with 200 OK ping verification) ----
            if sub == "include":
                if len(args) < 3:
                    await self._add_system_message(
                        "[yellow]A model is required.[/yellow] Usage: "
                        "[cyan]/phantombox --routes include <model>[/cyan] "
                        "(see exclusions with [cyan]exclude --status[/cyan])."
                    )
                    return
                await self._add_system_message(f"[dim]Pinging '{args[2]}' to verify it still returns 200 OK…[/dim]")
                ok, msg = await asyncio.to_thread(include_route, args[2])
                style = "green" if ok else "yellow"
                await self._add_system_message(f"[{style}]{msg}[/{style}]")
                return

            # ---- shuffle / shuffle off / shuffle --status ----
            if sub == "shuffle":
                if len(rest) > 1 and rest[1] in ("--status", "status"):
                    await self._send_route_status("shuffle", is_shuffle_mode(), "ON — every call picks a random verified model (only one verified model = always that model)", "OFF — routes are ordered fastest-first")
                    return
                turning_off = len(rest) > 1 and rest[1] in ("off", "disable", "no")
                set_shuffle_mode(not turning_off)
                if not turning_off:
                    # Shuffle means a fresh random pick every call: drop the
                    # mid-turn pin so the previous winner can't be preferred.
                    from phantombox.providers import clear_pinned_router_model
                    clear_pinned_router_model()
                self._update_status_model()
                state = "disabled" if turning_off else "ENABLED"
                await self._add_system_message(
                    f"[cyan]Route shuffle mode {state}.[/cyan] "
                    + ("Routes fall back to fastest-first ordering." if turning_off else "Every call now randomly picks one of the verified routes (falling back to the next random route if it errors).")
                    + f"\n[dim]Prompt tag now shows: phantombox/routes{self._get_router_mode_suffix() or ''}[/dim]"
                )
                return

            # ---- overdrive <model> / overdrive off / overdrive --status ----
            if sub == "overdrive":
                if len(rest) > 1 and rest[1] in ("--status", "status"):
                    current = get_overdrive_model()
                    await self._send_route_status("overdrive", bool(current), f"ON — locked to {current} until its quota dies", "OFF — adaptive fastest-first routing")
                    return
                if len(rest) > 1 and rest[1] in ("off", "disable", "none", "no"):
                    clear_overdrive_model()
                    self._update_status_model()
                    await self._add_system_message("[cyan]Overdrive disengaged.[/cyan] Routing returns to adaptive fastest-first.")
                    return
                if len(args) > 2:
                    ok, msg = set_overdrive_model(args[2])
                    if ok:
                        from phantombox.providers import clear_pinned_router_model
                        clear_pinned_router_model()
                    self._update_status_model()
                    style = "green" if ok else "yellow"
                    suffix_note = f"\n[dim]Prompt tag now shows: phantombox/routes{self._get_router_mode_suffix() or ''}[/dim]" if ok else ""
                    await self._add_system_message(f"[{style}]{msg}[/{style}]{suffix_note}")
                    return
                current = get_overdrive_model()
                await self._add_system_message(
                    f"Overdrive is currently: [bold]{current or 'OFF'}[/bold].\n"
                    f"Usage: [cyan]/phantombox --routes overdrive <model_name>[/cyan] to lock onto one model, add [cyan]off[/cyan] to release, or [cyan]--status[/cyan] to check."
                )
                return

            # ---- provider <name> / provider off / provider --list ----
            if sub == "provider" or (rest and rest[0] == "providers"):
                # provider --list (also tolerate the 'roviders --list' typo)
                if len(rest) > 1 and rest[1] in ("--status", "status"):
                    current = get_provider_filter()
                    await self._send_route_status("provider", bool(current), f"ON — only routing through '{current}'", "OFF — all connected providers considered")
                    return
                if len(rest) > 1 and rest[1] in ("--list", "list", "--ls"):
                    from phantombox.providers import list_connected_providers, get_provider
                    conn = [p for p in list_connected_providers() if p != "phantombox"]
                    active = get_provider_filter()
                    counts: dict[str, int] = {}
                    for v in get_verified_models():
                        pid_v = (v.get("provider") or "").lower()
                        counts[pid_v] = counts.get(pid_v, 0) + 1
                    lines = ["[bold cyan]Connected Providers:[/bold cyan]"]
                    if not conn:
                        lines.append("  [dim](none — connect one with /providers --connect)[/dim]")
                    for p in conn:
                        mark = " [bold green](active filter)[/bold green]" if p == active else ""
                        info = get_provider(p) or {}
                        n = counts.get(p.lower(), 0)
                        routes = f"{n} verified route(s)" if n else "[yellow]no verified routes — run rescan[/yellow]"
                        lines.append(f"  • [bold]{p}[/bold] ({info.get('name', p)}) — {routes}{mark}")
                    current = get_provider_filter()
                    lines.append(f"\nActive provider filter: [bold]{current or 'OFF'}[/bold]")
                    lines.append(
                        "[dim]Use these exact names (or 'Claude'/'Groq'/'NVIDIA' style tags) with:\n"
                        "  /phantombox --routes rescan <name>\n"
                        "  /phantombox --routes provider <name>[/dim]"
                    )
                    await self._add_system_message("\n".join(lines))
                    return
                if len(rest) > 1 and rest[1] in ("off", "disable", "none", "no"):
                    clear_provider_filter()
                    self._update_status_model()
                    await self._add_system_message("[cyan]Provider filter disabled.[/cyan] Routing again considers all connected providers.")
                    return
                if len(args) > 2:
                    # Resolve + (when needed) live-probe off the UI thread so the
                    # interface keeps animating while the provider is verified.
                    ok, msg = await asyncio.to_thread(set_provider_filter, args[2])
                    self._update_status_model()
                    style = "green" if ok else "yellow"
                    suffix_note = f"\n[dim]Prompt tag now shows: phantombox/routes{self._get_router_mode_suffix() or ''}[/dim]" if ok else ""
                    await self._add_system_message(f"[{style}]{msg}[/{style}]{suffix_note}")
                    return
                # bare 'provider' -> status
                current = get_provider_filter()
                await self._add_system_message(
                    f"Provider filter is currently: [bold]{current or 'OFF'}[/bold].\n"
                    f"Usage: [cyan]/phantombox --routes provider <provider_name>[/cyan] (add [cyan]off[/cyan] to disable, or [cyan]--status[/cyan] to check), "
                    f"or [cyan]/phantombox --routes provider --list[/cyan] to see connected providers."
                )
                return

            # ---- excluded --list ----
            if sub in ("excluded", "exclusions"):
                excluded = get_excluded_models()
                if excluded:
                    lines = [f"[bold cyan]Excluded routes ({len(excluded)}):[/bold cyan]"]
                    lines += [f"  • {e}" for e in excluded]
                    lines.append("\n[dim]Re-include with: /phantombox --routes include <model> (verified by a live 200 OK ping)[/dim]")
                    await self._add_system_message("\n".join(lines))
                else:
                    await self._add_system_message("No routes are currently excluded.")
                return

            force_rescan = sub in ("--rescan", "rescan", "refresh")
            # Targeted rescan: /phantombox --routes rescan <provider>
            scan_provider = None
            if force_rescan and len(args) > 2 and args[2].lower() not in ("--all", "all"):
                scan_provider = args[2]
                force_rescan = True
            verified = get_verified_models()

            if force_rescan or not verified:
                # Animated "Scanning Routes" spinner while the full probe runs
                spinner = SpinnerThinking(color="#38bdf8", label_text="Scanning Routes…")
                warning = Static(
                    "[red]⚠ If you have many providers connected, it might take a while to ping all of the models[/red]",
                    id="scan-warning",
                )
                try:
                    chat_view = self.query_one("#chat-view", ChatLog)
                    await chat_view.mount(spinner)
                    await chat_view.mount(warning)
                    self._scroll_after_append(chat_view, force=True)
                except Exception:
                    spinner = None
                    warning = None

                try:
                    if scan_provider:
                        # Resolve the name exactly as --list prints it. A name that
                        # resolves is always treated as found; only the scan result
                        # decides between 'no models' and 'no 200 OK'.
                        from phantombox.router import _resolve_connected_provider
                        from phantombox.providers import fetch_cached_or_default_models
                        resolved_pid = _resolve_connected_provider(scan_provider)
                        if not resolved_pid:
                            from phantombox.providers import list_connected_providers
                            conn = [p for p in list_connected_providers() if p != "phantombox"]
                            await self._add_system_message(
                                f"[yellow]'{scan_provider}' is not a connected provider. "
                                f"Connected: {', '.join(conn) if conn else 'none'}.[/yellow]\n"
                                f"[dim]Run [cyan]/phantombox --routes provider --list[/cyan] for the exact names, "
                                f"or [cyan]/providers --connect[/cyan] to add a provider.[/dim]"
                            )
                            return
                        await self._add_system_message(
                            f"[dim]Targeted scan: pinging only [bold]{resolved_pid}[/bold] models…[/dim]"
                        )
                        verified = await scan_all_routes(provider_filter=resolved_pid, force_catalog=True)
                        catalog = fetch_cached_or_default_models(resolved_pid)
                        if not catalog:
                            await self._add_system_message(
                                f"[yellow]No models found for provider '{resolved_pid}'.[/yellow]\n"
                                f"Its model catalog endpoint returned nothing (invalid/expired API key, no access, "
                                f"or a provider without a catalog endpoint). Check the key via [cyan]/providers --connect[/cyan]."
                            )
                            return
                        if not verified:
                            await self._add_system_message(
                                f"[yellow]No 200 OK routes for provider '{resolved_pid}'.[/yellow]\n"
                                f"{len(catalog)} model(s) were found but none answered a probe "
                                f"(quota exhausted, rate limited, or unsupported models)."
                            )
                            return
                    else:
                        verified = await scan_all_routes(force_catalog=True)
                finally:
                    for w in (spinner, warning):
                        if w:
                            try:
                                await w.remove()
                            except Exception:
                                pass
            else:
                # Instantly show the last scan; a background re-scan refreshes silently
                await self._add_system_message(
                    "[dim]Showing last verified routes. Add [cyan]rescan[/cyan] to force a fresh ping of every model "
                    "(or [cyan]rescan <provider>[/cyan] to ping just one provider)."
                )

            if not verified:
                await self._add_system_message(
                    "[yellow]No working routes found. Check that your provider API keys have valid quota via [cyan]/providers --connect[/cyan].[/yellow]"
                )
                return

            lines = [
                "[bold cyan]PhantomBox Verified Routes[/bold cyan] "
                f"({len(verified)} models returning 200 OK):",
            ]
            for v in verified:
                lat = v.get("last_latency", 0)
                lat_str = f"{lat:.2f}s" if lat >= 1.0 else f"{int(lat*1000)}ms"
                from phantombox.capabilities import supports_tools
                cap = supports_tools(str(v.get('provider') or ""), str(v.get('model_id') or ""))
                cap_str = "" if cap is not False else " [yellow](no tools)[/yellow]"
                lines.append(f"  • [bold]{v.get('provider')}/{v.get('model_id')}[/bold] — [green]{lat_str}[/green]{cap_str}")
            lines.append(
                "\n[dim]Switch to phantombox/router in /models to tap these routes instantly. "
                "Routes refresh via /phantombox --routes rescan, or automatically scraped on error.[/dim]"
            )
            await self._add_system_message("\n".join(lines))
            return

        if not args or args[0].lower() in ("--router", "-r", "router"):
            cfg = get_router_config()
            verified = get_verified_models()

            lines = [
                "[bold cyan]PhantomBox Autonomous Smart Router Status[/bold cyan]",
                f"• Active Model Identifier: [bold #f97316]phantombox/router[/bold #f97316]",
                f"• Strategy: [green]{cfg.get('strategy', 'adaptive')}[/green] (prioritize proven working models)",
                f"• Probe Timeout per Model: [dim]{cfg.get('timeout_per_attempt', 6.0)}s[/dim]",
                f"• Verified 200 OK Models ({len(verified)}):",
            ]
            if verified:
                for v in verified:
                    p = v.get("provider")
                    m = v.get("model_id")
                    count = v.get("success_count", 1)
                    lat = v.get("last_latency", 0)
                    lines.append(f"    - [bold]{p}/{m}[/bold] (pings: {count}, last: {lat}s)")
            else:
                lines.append("    [dim](No models benchmarked yet. Switch to 'phantombox/router' in /models to start auto-routing!)[/dim]")

            lines.append("\n[bold]Router Commands:[/bold]")
            lines.append("  • [cyan]/phantombox --routes[/cyan] - Show every cloud model currently returning 200 OK")
            lines.append("  • [cyan]/phantombox --routes rescan[/cyan] - Re-ping all cloud models now and rebuild the verified route table")
            lines.append("  • [cyan]/phantombox --routes rescan <provider>[/cyan] - Faster: re-ping only one provider's models (e.g. rescan gemini)")
            lines.append("  • [cyan]/phantombox --routes exclude <model>[/cyan] - Explicitly exclude a model from the route list ([cyan]--status[/cyan] to check)")
            lines.append("  • [cyan]/phantombox --routes include <model>[/cyan] - Re-include an excluded model (verified via live 200 OK ping)")
            lines.append("  • [cyan]/phantombox --routes shuffle[/cyan] - Random verified model on every call (add [cyan]off[/cyan] / [cyan]--status[/cyan])")
            lines.append("  • [cyan]/phantombox --routes overdrive <model>[/cyan] - Commit to one model until quota dies (add [cyan]off[/cyan] / [cyan]--status[/cyan])")
            lines.append("  • [cyan]/phantombox --routes provider <name>[/cyan] - Only route through a specific provider (add [cyan]off[/cyan] / [cyan]--status[/cyan] / [cyan]--list[/cyan])")
            lines.append("  • [cyan]/phantombox --routes --status[/cyan] - Show every routing mode's ON/OFF state and the current prompt tag")
            lines.append("  • [dim]Prompt tag reflects the active mode: phantombox/routes → /shuffle, /<provider>, or /overdrive[/dim]")
            lines.append("  • [cyan]/models phantombox/router[/cyan] - Switch active chat model to Smart Router")
            lines.append("  • [cyan]/phantombox --router clear[/cyan] - Reset verified routes history")
            lines.append("  • [cyan]/phantombox --router timeout <seconds>[/cyan] - Set per-model probe timeout")

            # Check if sub-actions were passed (e.g. /phantombox --router clear)
            if len(args) > 1:
                subaction = args[1].lower()
                if subaction == "clear":
                    clear_router_history()
                    await self._add_system_message("[yellow]Router verified models cache cleared successfully.[/yellow]")
                    return
                elif subaction in ("attempts", "max") and len(args) > 2 and args[2].isdigit():
                    new_val = int(args[2])
                    cfg["max_exploratory_attempts"] = new_val
                    save_router_config(cfg)
                    await self._add_system_message(f"Max exploratory attempts set to: [bold cyan]{new_val}[/bold cyan]")
                    return
                elif subaction in ("timeout", "t") and len(args) > 2:
                    try:
                        new_t = float(args[2])
                        cfg["timeout_per_attempt"] = new_t
                        save_router_config(cfg)
                        await self._add_system_message(f"Probe timeout per model set to: [bold cyan]{new_t}s[/bold cyan]")
                        return
                    except Exception:
                        pass

            await self._add_system_message("\n".join(lines))
            return

        await self._add_system_message(
            "Usage:\n"
            "  • [cyan]/phantombox --routes[/cyan] - Show verified 200 OK routes (add [cyan]rescan[/cyan] to re-ping every model now)\n"
            "  • [cyan]/phantombox --routes rescan <provider>[/cyan] - Faster targeted re-ping of just one provider\n"
            "  • [cyan]/phantombox --routes exclude|include|shuffle|overdrive|provider ...[/cyan] - Advanced route controls\n"
            "  • [cyan]/phantombox --routes --status[/cyan] - Show every routing mode's ON/OFF state\n"
            "  • [cyan]/phantombox --router[/cyan] - View or configure the Smart Router."
        )

    def _get_all_available_models(self) -> list[tuple[str, str, bool]]:
        """Collect local downloaded models on disk AND models from connected cloud providers."""
        downloaded_paths = list_downloaded_models()
        running = list_running()

        options: list[tuple[str, str, bool]] = []
        seen = set()

        # 1. Local downloaded models
        for p in downloaded_paths:
            fname = p.name.lower()
            stem = p.stem.lower()
            matched_key = None
            for k, info in RECOMMENDED_MODELS.items():
                if info["filename"].lower() == fname or k.lower() in stem:
                    matched_key = k
                    break

            canonical_name = matched_key if matched_key else p.stem
            if canonical_name in seen:
                continue
            seen.add(canonical_name)

            is_current = (
                canonical_name == self.model_name
                or stem == self.model_name.lower()
            )
            is_running = (canonical_name in running or stem in running)

            port_str = ""
            if is_running and canonical_name in running:
                port_str = f" (port {running[canonical_name].get('port', 8080)})"
            curr_str = " [bold green]CURRENT[/]" if is_current else ""
            run_dot = "●" if is_running else "○"

            label = f"{run_dot} [cyan]LOCAL[/] {canonical_name}{port_str}{curr_str}"
            options.append((canonical_name, label, is_running))

        # PhantomBox Smart Router Entry (Priority top entry)
        is_router_current = (self.model_name in ("phantombox/router", "router"))
        r_curr_str = " [bold green]CURRENT[/]" if is_router_current else ""
        options.append(("phantombox/router", f"● [magenta]ROUTER[/] phantombox/router (Auto Router){r_curr_str}", True))

        # PhantomBox Subagents Mode Entry
        is_sub_current = (self.model_name in ("phantombox/subagents", "subagents"))
        s_curr_str = " [bold green]CURRENT[/]" if is_sub_current else ""
        options.append(("phantombox/subagents", f"● [magenta]AGENTS[/] phantombox/subagents (Auto Router + Helper Subagent){s_curr_str}", True))

        # 2. Cloud / API provider models
        connected_pids = list_connected_providers()
        for pid in connected_pids:
            if pid == "phantombox":
                continue
            p_info = get_provider(pid)
            if not p_info:
                continue
            models_list = fetch_cached_or_default_models(pid)
            import rich.markup

            tag = rich.markup.escape(str(p_info.get("tag", p_info.get("name", pid))))
            for mid in models_list:
                full_model_id = f"{pid}:{mid}"
                is_current = (
                    full_model_id == self.model_name
                    or f"{pid}/{mid}" == self.model_name
                    or (pid == "anthropic" and f"claude/{mid}" == self.model_name)
                )
                curr_str = " [bold green]CURRENT[/]" if is_current else ""
                from phantombox.capabilities import tool_capability_label
                cap = tool_capability_label(pid, mid)
                cap_str = "" if cap == "tools: yes" else f" [dim]({cap})[/dim]"
                score_str = mode_score_suffix(mid, self.mode)
                score_tag = f" [dim green]({score_str})[/dim green]" if score_str else ""
                label = f"● [cyan]{tag}[/] {mid}{score_tag}{cap_str}{curr_str}"
                options.append((full_model_id, label, True))

        # 3. Connected Remote PhantomBox Servers (/server --connect)
        from phantombox.server import list_remote_servers
        remote_servers = list_remote_servers()
        for srv_name, srv_conf in remote_servers.items():
            cached_models = srv_conf.get("cached_models", ["default"])
            for r_mid in cached_models:
                full_model_id = f"server/{srv_name}/{r_mid}"
                is_current = (full_model_id == self.model_name)
                curr_str = " [bold green]CURRENT[/]" if is_current else ""
                label = f"● [cyan]SERVER {srv_name}[/] {r_mid}{curr_str}"
                options.append((full_model_id, label, True))

        return options

    def _get_provider_model_groups(self) -> dict[str, dict[str, Any]]:
        """Group all available models by provider for hierarchical selection in /models."""
        from phantombox.capabilities import tool_capability_label
        from phantombox.providers import list_connected_providers, get_provider, fetch_cached_or_default_models
        groups: dict[str, dict[str, Any]] = {}

        # 1. PhantomBox Autonomous Smart Router & Subagents
        groups["phantombox"] = {
            "name": "PhantomBox Smart Router",
            "direct_model": False,
            "models": [
                ("phantombox/router", "phantombox/router (Auto Router - optimal model per task)"),
                ("phantombox/subagents", "phantombox/subagents (Auto Router + Autonomous Helper Subagents)"),
            ],
        }

        # 2. Local Models (llama.cpp)
        from phantombox.models import list_downloaded_models, RECOMMENDED_MODELS
        local_paths = list_downloaded_models()
        if local_paths:
            local_items = []
            for p in local_paths:
                fname = p.name.lower()
                stem = p.stem.lower()
                matched_key = None
                for k, info in RECOMMENDED_MODELS.items():
                    if info["filename"].lower() == fname or k.lower() in stem:
                        matched_key = k
                        break
                cname = matched_key if matched_key else p.stem
                local_items.append((cname, f"{cname} (Offline local model)"))
            groups["local"] = {
                "name": "Local Models (llama.cpp)",
                "direct_model": False,
                "models": local_items,
            }

        # 3. Connected Cloud LLM Providers
        connected_pids = list_connected_providers()
        for pid in connected_pids:
            if pid == "phantombox":
                continue
            p_info = get_provider(pid)
            if not p_info:
                continue
            models_list = fetch_cached_or_default_models(pid)
            if not models_list:
                continue
            p_name = p_info.get("name", pid)
            m_items = []
            allowed, rejected = filter_models_for_mode(self.mode, models_list)
            is_build = self.mode == "build"
            for mid in allowed:
                full_model_id = f"{pid}:{mid}"
                cap = tool_capability_label(pid, mid)
                cap_str = "" if cap == "tools: yes" else f" [dim]({cap})[/dim]"
                if is_build:
                    rating = build_model_rating(mid)
                    rating_tag = f" [{rating['fg']} on {rating['bg']}] {rating['label']} [/]"
                    score = rating.get("score")
                    bench = rating.get("bench")
                    score_str = (
                        f" [dim]{bench} {score:g}%[/dim]"
                        if score is not None and bench
                        else ""
                    )
                    score_tag = f"{rating_tag}{score_str}"
                else:
                    score_str = mode_score_suffix(mid, self.mode)
                    score_tag = f" [dim green]({score_str})[/dim green]" if score_str else ""
                m_items.append((full_model_id, f"{mid}{score_tag}{cap_str}"))

            if not m_items:
                # Every catalog model was gated out. Say why instead of hiding
                # the provider entirely, so the gate is never mistaken for a bug.
                reason = rejected[0][1] if rejected else "no models in this mode"
                m_items.append((f"{pid}:__none__", f"[dim]no qualifying models in {mode_info(self.mode)['label']} \u2014 {reason}[/dim]"))

            groups[pid] = {
                "name": p_name,
                "direct_model": False,
                "models": m_items,
            }

        # 4. Remote PhantomBox Servers
        from phantombox.server import list_remote_servers
        remote_servers = list_remote_servers()
        for srv_name, srv_conf in remote_servers.items():
            cached_models = srv_conf.get("cached_models", ["default"])
            m_items = [(f"server/{srv_name}/{r_mid}", r_mid) for r_mid in cached_models]
            groups[f"server_{srv_name}"] = {
                "name": f"Remote Server: {srv_name}",
                "direct_model": False,
                "models": m_items,
            }

        return groups

    def _open_models_picker(self) -> None:
        """Show hierarchical provider -> model picker."""
        groups = self._get_provider_model_groups()

        def on_selected(choice: str | None) -> None:
            target_prompt = (
                self.query_one("#welcome-prompt", PromptArea)
                if self.in_welcome_mode
                else self.query_one("#dock-prompt", PromptArea)
            )
            target_prompt.focus()

            if choice and choice != self.model_name:
                self.run_worker(self._switch_to_model(choice))

        self.push_screen(ModelPickerModal(self.model_name, groups, theme_color=self.theme_color), on_selected)

    async def _open_models_picker_async(self) -> None:
        """Load every connected provider's live catalog, then open /models.

        Previously /models opened instantly from whatever happened to be in the
        in-memory cache, so a fresh chat session showed only local models until
        the background warm-up finished (or forever, if it had failed). Now the
        catalogs are fetched concurrently right before the picker opens.
        """
        from phantombox.providers import list_connected_providers, fetch_provider_models

        pids = [p for p in list_connected_providers() if p != "phantombox"]
        if pids:
            self._switch_to_chat()
            status = None
            try:
                chat_view = self.query_one("#chat-view", ChatLog)
                status = SpinnerThinking(color="#38bdf8", label_text="Loading provider models…")
                await chat_view.mount(status)
                self._scroll_after_append(chat_view, force=True)
            except Exception:
                status = None
            try:
                await asyncio.gather(*(fetch_provider_models(pid) for pid in pids))
            except Exception:
                pass
            finally:
                if status is not None:
                    try:
                        await status.remove()
                    except Exception:
                        pass

        self._open_models_picker()

    @staticmethod
    def _resolve_valid_model_argument(target: str, available: list[tuple[str, str, bool]]) -> tuple[str | None, str]:
        """Map a user-typed /models argument onto a real, selectable model.

        Returns (canonical_id, "") on success or (None, reason) on failure.

        Arguments are only ever accepted when they identify a model the user is
        actually allowed to pick: exact id, ``provider/model``, ``provider:model``,
        a bare model id, or a router mode tag (``phantombox/router/shuffle``).
        Everything else is rejected instead of being silently turned into a
        llama.cpp start attempt for a model that does not exist.
        """
        raw = (target or "").strip()
        if not raw:
            return None, "No model given."

        lower = raw.lower()
        ids = [mid for mid, _label, _ok in available]
        lower_map = {mid.lower(): mid for mid in ids}

        # 1. Exact identifier as the picker uses it.
        if lower in lower_map:
            return lower_map[lower], ""

        # 2. Router modes with an optional suffix (shuffle / overdrive / provider).
        from phantombox.providers import split_router_mode_suffix

        base, mode = split_router_mode_suffix(raw)
        if base.lower() in ("phantombox/router", "phantombox/routes", "router"):
            if not mode:
                return "phantombox/router", ""
            if mode == "shuffle":
                from phantombox.router import set_shuffle_mode

                set_shuffle_mode(True)
                return "phantombox/router", ""
            if mode == "overdrive":
                # Overdrive needs a model: the user must supply one.
                return None, (
                    "'/models phantombox/router/overdrive' needs a model. Use "
                    "[cyan]/phantombox --routes overdrive <model>[/cyan] and then "
                    "[cyan]/models phantombox/router/overdrive[/cyan]."
                )
            from phantombox.router import set_provider_filter

            ok, msg = set_provider_filter(mode)
            if not ok:
                return None, msg
            return "phantombox/router", ""

        # 3. 'provider:model' / 'provider/model' spelled with a known provider.
        from phantombox.providers import get_provider

        provider_part, sep, rest = raw.partition(":") if ":" in raw else raw.partition("/")
        p_info = get_provider(provider_part.lower()) if sep else None
        if p_info and rest:
            candidate = f"{p_info['id']}:{rest}"
            if candidate.lower() in lower_map:
                return lower_map[candidate.lower()], ""
            return None, (
                f"'{rest}' is not in {p_info.get('name', p_info['id'])}'s catalog. "
                "Run [cyan]/models[/cyan] to pick from the available models."
            )

        # 4. Bare model id that belongs to a connected provider.
        suffix_hits = [mid for mid in ids if mid.lower().endswith(f":{lower}")]
        if len(suffix_hits) == 1:
            return suffix_hits[0], ""
        if len(suffix_hits) > 1:
            listed = ", ".join(suffix_hits[:6])
            return None, (
                f"'{raw}' exists on more than one provider. Be specific: {listed}"
            )

        # 5. Local model names (picker shows them unqualified).
        if any(mid.lower() == lower for mid, _l, _o in available if not mid.startswith(("phantombox", "server/", "remote/"))):
            return lower, ""

        return None, (
            f"'{raw}' is not a valid model. Run [cyan]/models[/cyan] to choose from the "
            "available local and connected cloud models."
        )

    @staticmethod
    def _split_router_imprint(text: str) -> tuple[str, bool]:
        """Strip a textual 'Response returned by …' footer out of streamed text.

        Returns (clean_text, had_imprint). Attribution is rendered once, from
        router_meta, so any footer embedded in the body is removed here.
        """
        if "Response returned by:" not in text:
            return text, False
        marker = text.find("Response returned by:")
        clean = text[:marker]
        # Drop the '---' rule and blank lines that precede the footer.
        clean = clean.rstrip()
        while clean.endswith("---"):
            clean = clean[:-3].rstrip()
        return clean, True

    def _imprint_line(self) -> str:
        """Single attribution line for the last routed reply (empty if none)."""
        meta = getattr(self, "_last_router_meta", {}) or {}
        if not meta or meta.get("overdrive_failed"):
            return ""
        model = meta.get("model")
        if not model:
            return ""
        sub = " [bold cyan](subagent1)[/bold cyan]" if meta.get("subagents_mode") else ""
        return (
            f"[dim]Response returned by:[/dim] [bold cyan]{model}[/bold cyan] "
            f"[dim]via[/dim] [bold #f97316]phantombox[/bold #f97316]{sub} "
            f"[dim]after[/dim] [bold green]{meta.get('time', '')}[/bold green]"
        )

    def _is_mode_gated_target(self, model_id: str) -> bool:
        """True when ``model_id`` is a cloud model that the active mode gates.

        Local llama.cpp models and remote PhantomBox servers are not gated: they
        expose no benchmark scores in our catalog, and the local model is the
        offline fallback that must stay selectable in every mode.
        """
        mid = (model_id or "").strip()
        if not mid or mid.startswith("phantombox/"):
            return False
        if mid.startswith("server/"):
            return False
        if not mode_info(self.mode).get("bench"):
            return False
        # Only 'provider:model' cloud identifiers carry benchmark scores.
        return ":" in mid

    def _record_recent_model(self, m_name: str) -> None:
        """Keep track of recently selected models in persistent config."""
        try:
            cfg = load_config()
            rec = [m for m in cfg.get("recent_models", []) if m != m_name]
            rec.insert(0, m_name)
            set_config_val("recent_models", rec[:10])
        except Exception:
            pass

    async def _switch_to_model(self, target_name: str) -> None:
        """Switch active model, supporting local llama servers and connected cloud providers."""
        self._switch_to_chat()
        target_key = target_name.strip()

        # Validate against the REAL selectable set before doing anything. Without
        # this, any string was accepted and then handed to the local-server
        # starter, which failed with a confusing 'could not start' error.
        try:
            available = self._get_all_available_models()
        except Exception:
            available = []
        resolved, reason = self._resolve_valid_model_argument(target_key, available)
        if resolved is None:
            await self._add_system_message(f"[yellow]{reason}[/yellow]")
            return
        if resolved != target_key:
            target_key = resolved
            self._update_status_model()

        # Mode gate: a model that does not clear the active mode's benchmark
        # must not become active, even when named explicitly with
        # '/models <model>'.
        #
        # Only cloud/provider models are gated. Local llama.cpp models carry no
        # public benchmark score, and they are the offline fallback -- gating
        # them would leave a mode with no usable model at all on a machine with
        # no provider keys. Router/subagents forward to gated models and are
        # filtered inside stream_router_completion instead.
        if self._is_mode_gated_target(target_key):
            ok, reason = model_qualifies(self.mode, target_key)
            if not ok:
                info = mode_info(self.mode)
                await self._add_system_message(
                    f"[yellow]{format_model_display_name(target_key)} cannot be used in "
                    f"{info['label']} mode[/yellow] \u2014 {reason}.\n"
                    f"Run [cyan]/models[/cyan] to pick a qualifying model, or switch mode "
                    f"by clicking [bold]Mode:[/bold] in the prompt box (or [cyan]/mode <name>[/cyan])."
                )
                return

        self._record_recent_model(target_key)

        # Check if target is a remote provider model
        if target_key in ("phantombox/router", "router"):
            self.model_name = "phantombox/router"
            self._update_status_model()
            await self._add_system_message(
                "Switched to [bold #f97316]PhantomBox Smart Router[/bold #f97316].\n"
                "The router will automatically probe connected cloud providers until a 200 OK response is found."
            )
            return

        if target_key in ("phantombox/subagents", "subagents"):
            self.model_name = "phantombox/subagents"
            self.session_subagent = "subagent1"
            self._update_status_model()
            await self._add_system_message(
                "Switched to [bold #f97316]PhantomBox Subagents Mode[/bold #f97316].\n"
                "In this mode, the Smart Router executes prompts and dynamically spins up helper subagent 'subagent1' (with suggestions) using responsive 200 OK pings."
            )
            return

        p_info, raw_mid = parse_model_identifier(target_key)
        if not p_info:
            # Check if target matches a model from any connected provider (e.g. user typed /models gpt-4o)
            for pid in list_connected_providers():
                cached = fetch_cached_or_default_models(pid)
                if target_key in cached or target_key.lower() in [m.lower() for m in cached]:
                    p_info = get_provider(pid)
                    raw_mid = target_key
                    target_key = f"{pid}:{raw_mid}"
                    break

        if p_info:
            pid = p_info["id"]
            if not is_provider_connected(pid):
                await self._add_system_message(
                    f"[yellow]Provider '{p_info['name']}' is not connected.[/yellow] "
                    f"Run [cyan]/providers --connect[/cyan] to connect your API key."
                )
                return

            self.model_name = target_key
            self._update_status_model()
            display_name = format_model_display_name(self.model_name)
            await self._add_system_message(
                f"Switched to remote model [bold #f97316]{display_name}[/bold #f97316] via [cyan]{p_info['name']}[/cyan]."
            )
            return

        # Local model logic
        running = list_running()
        if target_key in running:
            self.model_name = target_key
            self.port = running[target_key]["port"]
            self._update_status_model()
            await self._add_system_message(
                f"Switched to running model [bold #f97316]{self.model_name}[/bold #f97316] on port {self.port}."
            )
            return

        # Attempt to auto-start if already downloaded
        await self._add_system_message(f"Starting model server for [bold]{target_key}[/bold]...")
        used_ports = [info.get("port", 8080) for info in running.values()]
        new_port = 8080
        while new_port in used_ports:
            new_port += 1

        success = start_model(target_key, port=new_port)
        if success:
            running = list_running()
            if target_key in running:
                self.model_name = target_key
                self.port = running[target_key]["port"]
                self._update_status_model()
                await self._add_system_message(
                    f"Model [bold #f97316]{self.model_name}[/bold #f97316] started and connected on port {self.port}."
                )
                return

        await self._add_system_message(
            f"[red]Could not start '{target_key}'.[/red] "
            f"Please ensure it is downloaded or connect a provider with [cyan]/providers --connect[/cyan]."
        )

    async def _send_user_message(self, text: str) -> None:
        self._record_history(text)
        if self._is_generating:
            self._stop_requested = True
            if self._current_assistant_msg:
                try:
                    await self._current_assistant_msg.remove()
                except Exception:
                    pass
                self._current_assistant_msg = None
            if self._current_thinking_container:
                try:
                    await self._current_thinking_container.remove()
                except Exception:
                    pass
                self._current_thinking_container = None
            await self._add_system_message("[dim italic]Previous response interrupted by new message.[/dim italic]")

        self._stop_requested = False
        self._is_generating = True
        # Attribution for THIS turn only (a stale value must never leak through).
        self._last_router_meta = {}

        # Clear any pinned router model from previous turns so new user message gets a fresh optimal route
        from phantombox.providers import clear_pinned_router_model
        clear_pinned_router_model()

        # Reset synthesis attempt counter for new turn
        self._synthesis_attempts = 0

        self.messages.append({"role": "user", "content": text})
        self._update_status_model()
        chat_view = self.query_one("#chat-view", ChatLog)

        # Append the new turn at the bottom of the chronological log.  The
        # user message is the turn anchor; ChatLog pins it once it reaches the
        # top of the viewport and lets the assistant content flow underneath.
        self._pinned_user_msg = ChatMessage(self.user_name, text, "user", sender_color=self.user_color)
        await chat_view.mount(self._pinned_user_msg)

        # Mount assistant message container ONCE with empty content.  It stays
        # in the log and is updated in-place for smooth streaming.
        self._current_assistant_msg = ChatMessage(
            self.assistant_name,
            "",
            "assistant",
            sender_color=self.assistant_color,
        )
        await chat_view.mount(self._current_assistant_msg)

        # Add streaming spinner at the live tail.
        self._stream_spinner = SpinnerThinking(color=self.assistant_color, label_text="Thinking…", id="active-stream-spinner")
        await chat_view.mount(self._stream_spinner)

        # Keep the live tail visible until the user scrolls away.
        chat_view.anchor(True)

        # Launch streaming worker
        self._stream_completion()

    async def _force_synthesis(self, chat_view) -> None:
        """Fallback: directly ask the model to synthesize a final response from tool results.

        Called when the normal tool-loop seems stuck (model not responding after tools).
        Uses the new smooth display approach - mounts assistant message once, updates in-place.
        """
        try:
            # Mount assistant message for synthesis (replaces any existing)
            if self._current_assistant_msg:
                try:
                    await self._current_assistant_msg.remove()
                except Exception:
                    pass
            
            self._current_assistant_msg = ChatMessage(
                self.assistant_name,
                "",
                "assistant",
                sender_color=self.assistant_color,
            )
            await chat_view.mount(self._current_assistant_msg)
            
            # Add spinner
            self._stream_spinner = SpinnerThinking(color=self.assistant_color, label_text="Generating final response…", id="active-stream-spinner")
            await chat_view.mount(self._stream_spinner)
            self._follow_latest(chat_view)

            # Add a system prompt telling the model to synthesize a final answer
            synthesis_prompt = (
                "The previous tool calls have completed. Now provide a clear, concise final answer "
                "to the user's original request based on the tool results above. "
                "Do not call any more tools — just respond directly."
            )
            self.messages.append({"role": "system", "content": synthesis_prompt})

            # Stream the forced synthesis
            turn_tools = []  # No tools allowed for forced synthesis
            first_token = True
            full_reply = ""

            async for delta in stream_chat_deltas(
                self.model_name,
                self.port,
                self.messages,
                turn_tools,
            ):
                if self._stop_requested:
                    break
                raw_content = delta.get("content")
                if raw_content:
                    if first_token:
                        first_token = False
                        # Update spinner label
                        if self._stream_spinner:
                            try:
                                self._stream_spinner.set_label("Generating…")
                            except Exception:
                                pass
                    
                    full_reply += raw_content
                    if self._current_assistant_msg:
                        self._current_assistant_msg.update_content(full_reply)
                    self._follow_latest(chat_view)

            # Clean up spinner
            if self._stream_spinner:
                try:
                    await self._stream_spinner.remove()
                except Exception:
                    pass
                self._stream_spinner = None

            # Clean up and save
            self.messages.pop()  # Remove the synthesis prompt
            if full_reply:
                self.messages.append({"role": "assistant", "content": full_reply})
                await self._auto_save_session()

            # Show attribution
            imprint = self._imprint_line()
            if imprint and self._current_assistant_msg is not None:
                try:
                    line = self._current_assistant_msg.query_one("#message-imprint-line", Static)
                    line.update(imprint)
                    line.styles.display = "block"
                except Exception:
                    pass

        except Exception as e:
            await self._add_system_message(f"[red]Synthesis failed: {e}[/red]")
        finally:
            # Move pinned user message to chat history
            await self._finalize_pinned_message()
            self._is_generating = False
            self._current_assistant_msg = None
            self._stream_spinner = None
            self._update_status_model()

    def _discovery_guard(self, fn_name: str, fn_args: Dict[str, Any]) -> Optional[str]:
        """Block repeated discovery calls so a model cannot loop on search."""
        if fn_name == "search_tools":
            raw = fn_args.get("keywords") or []
            if isinstance(raw, str):
                keywords = [raw]
            elif isinstance(raw, (list, tuple)):
                keywords = [str(item) for item in raw]
            else:
                keywords = []
            signature = "|".join(sorted(k.strip().lower() for k in keywords if k.strip()))
            if signature and signature in self._search_signatures:
                return (
                    "Error: you already searched for these keywords. Use the tools you have "
                    "or call all_tools once; do not repeat the search."
                )
            if len(self._search_signatures) >= 6:
                return (
                    "Error: tool-search budget exhausted for this turn. Act with the tools "
                    "you already have."
                )
            if signature:
                self._search_signatures.add(signature)
            return None

        if fn_name == "all_tools":
            if self._all_tools_used:
                return (
                    "Error: all_tools was already used this turn. Stop searching and act with "
                    "the tools you have."
                )
            self._all_tools_used = True
            return None

        if fn_name == "search_skill":
            raw = fn_args.get("keywords") or []
            if isinstance(raw, str):
                keywords = [raw]
            elif isinstance(raw, (list, tuple)):
                keywords = [str(item) for item in raw]
            else:
                keywords = []
            signature = "|".join(sorted(k.strip().lower() for k in keywords if k.strip()))
            if signature and signature in self._skill_search_signatures:
                return (
                    "Error: duplicate skill search. Load the match you have or continue "
                    "without a skill."
                )
            if len(self._skill_search_signatures) >= 3:
                return "Error: skill-search budget exhausted. Continue the task without a skill."
            if signature:
                self._skill_search_signatures.add(signature)
            return None

        return None

    def _run_tool_call(
        self,
        fn_name: str,
        fn_args: Dict[str, Any],
        allowed_tools: Optional[set[str]],
    ) -> str:
        if fn_name == "todo":
            todo_store.set_phase(self._todo_scope(), self._build_phase)
        return execute_tool(
            fn_name,
            fn_args,
            provider_or_model=self.model_name,
            scope=self._todo_scope(),
            allowed_tools=sorted(allowed_tools) if allowed_tools is not None else None,
            include_terminal=True,
        )

    async def _render_tool_step(self, fn_name: str, fn_args: Dict[str, Any], tool_result: str) -> None:
        if fn_name == "internet_search":
            search_count = 0
            match = re.search(r"\((\d+)\s+pages found\)", tool_result)
            if match:
                search_count = int(match.group(1))
            else:
                search_count = len(re.findall(r"\[\d+\]", tool_result))
            await self._add_search_indicator(search_count, str(fn_args.get("query", "")))
            return
        if fn_name in ("create_file", "write_file", "edit_file", "delete_file"):
            await self._add_file_action_card(fn_name, tool_result)
            return
        if fn_name in ("run_command", "execute_command"):
            await self._add_command_card(fn_name, fn_args, tool_result)
            return
        await self._add_tool_message(fn_name, fn_args, tool_result)

    @work(exclusive=True)
    async def _stream_completion(self) -> None:
        """Stream completion from llama server in a background worker, handling tool calls.

        Smooth display: The assistant message is mounted ONCE at the start and updated
        in-place. No mount/remove cycles that cause visual jumps. The user message
        stays pinned above while the assistant response flows underneath.
        """
        chat_view = self.query_one("#chat-view")

        loop_count = 0
        # max_tool_loops is a runaway guard, not a quota. Each Plan & Build turn
        # may run Analyze, Planner, Coder and Reviewer, so the guard is generous.
        max_tool_loops = 48

        # Tool capability gate: sending tool schemas to a model that cannot use
        # them either does nothing (silently ignored) or, on some endpoints,
        # returns a hard 400. Decide once per turn and tell the user why.
        if self._stream_spinner:
            try:
                self._stream_spinner.set_label(self._tool_prep_label())
            except Exception:
                pass
        turn_tool_defs = await asyncio.to_thread(self._tools_for_active_model)
        turn_tools = list(turn_tool_defs)
        if self._stream_spinner:
            try:
                self._stream_spinner.set_label("Thinking…")
            except Exception:
                pass
        tools_note = ""
        if self._tools_disabled_notice_pending:
            self._tools_disabled_notice_pending = False
            tools_note = _TOOLS_UNAVAILABLE_NOTE
            await self._add_system_message(
                f"[yellow]This model ({self.model_name}) does not support tool calling.[/yellow] "
                "It will answer from its own knowledge only — no file or terminal tools.\n"
                "[dim]Switch to a tool-capable model with /models (look for 'tools: yes'), or use /phantombox --routes.[/dim]"
            )

        is_build = self.mode == "build" and bool(turn_tools)
        phase_order = list(BUILD_PHASE_ORDER) if is_build else []
        phase_index = 0
        phase_extra = ""
        phase_prefix = ""
        phase_todo_written = False
        phase_reminder_sent = False
        self._search_signatures = set()
        self._skill_search_signatures = set()
        self._all_tools_used = False

        if is_build:
            self._build_phase = phase_order[0]
            phase_extra = BUILD_PHASE_PROMPTS.get(self._build_phase, "")
            phase_prefix = f"**{phase_label(self._build_phase)} phase**\n\n"
            # Keep the full starting pool for the later phases, but send only
            # the analyze schemas now: analyze is prompt-only, with `todo` as
            # the build-intent signal.
            turn_tools = self._filter_tool_defs_for_phase(turn_tool_defs, self._build_phase)
            todo_store.clear_todos(self._todo_scope())
            todo_store.set_phase(self._todo_scope(), self._build_phase)
            self.todos = []
            self._persist_todos()
            self._update_todo_tag()
        else:
            self._build_phase = ""

        # Track the current assistant message widget (updated in place).
        current_assistant_msg = self._current_assistant_msg
        if is_build and current_assistant_msg:
            current_assistant_msg.update_content(phase_prefix)
        first_token = True
        full_reply = ""
        tools_retry_done = False

        while loop_count < max_tool_loops:
            if self._stop_requested:
                break
            # Context-window gate: refuse (with a specific message) when the
            # conversation needs more tokens than the selected model can hold.
            # Never silently truncate and never touch routing behaviour.
            suffix = "\n\n".join(part for part in (phase_extra, tools_note) if part)
            request_messages = self._messages_with_system_suffix(suffix)
            try:
                ctx_error = check_context_limit(self.model_name, request_messages)
            except Exception:
                ctx_error = None
            if ctx_error:
                self._is_generating = False
                # Clean up spinner
                if self._stream_spinner:
                    try:
                        await self._stream_spinner.remove()
                    except Exception:
                        pass
                    self._stream_spinner = None
                # Errors are not assistant replies: drop the empty assistant
                # bubble and show the error as a system row only.
                if current_assistant_msg:
                    try:
                        await current_assistant_msg.remove()
                    except Exception:
                        pass
                self._current_assistant_msg = None
                self._update_status_model()
                await self._add_system_message(f"[red]{ctx_error}[/red]")
                break
            loop_count += 1
            full_reply = ""
            tool_calls_dict: Dict[int, Dict[str, Any]] = {}

            try:
                async for delta in stream_chat_deltas(
                    self.model_name,
                    self.port,
                    request_messages,
                    turn_tools,
                ):
                    if self._stop_requested:
                        break

                    # Router attribution arrives as router_meta, not as text.
                    # The fallback branch of the router *also* appended a plain
                    # 'Response returned by ...' footer into the stream, so a
                    # routed turn rendered TWO imprints (one generated by the
                    # message body, a second printed separately by the caller).
                    # Capture the meta, strip any textual footer, and show exactly
                    # one attribution line.
                    meta = delta.get("router_meta")
                    if meta:
                        self._last_router_meta = meta

                    raw_content = delta.get("content")
                    if raw_content:
                        content_chunk, _had_imprint = self._split_router_imprint(raw_content)
                    else:
                        content_chunk = raw_content

                    # Handle tool calls stream chunk
                    raw_tool_calls = delta.get("tool_calls")
                    if raw_tool_calls:
                        for tc_delta in raw_tool_calls:
                            idx = tc_delta.get("index", 0)
                            if idx not in tool_calls_dict:
                                tool_calls_dict[idx] = {
                                    "id": tc_delta.get("id") or f"call_{idx}",
                                    "type": "function",
                                    "function": {
                                        "name": tc_delta.get("function", {}).get("name", ""),
                                        "arguments": "",
                                    },
                                }
                            else:
                                if tc_delta.get("id"):
                                    tool_calls_dict[idx]["id"] = tc_delta["id"]
                                if tc_delta.get("function", {}).get("name"):
                                    tool_calls_dict[idx]["function"]["name"] += tc_delta["function"]["name"]

                            # Preserve thought_signature and extra fields from Gemini / OpenAI-compat tools
                            for extra_k in ("thought_signature", "thoughtSignature", "extra_content"):
                                if tc_delta.get(extra_k):
                                    tool_calls_dict[idx][extra_k] = tc_delta[extra_k]
                                if tc_delta.get("function", {}).get(extra_k):
                                    tool_calls_dict[idx]["function"][extra_k] = tc_delta["function"][extra_k]

                            arg_chunk = tc_delta.get("function", {}).get("arguments", "")
                            if arg_chunk:
                                tool_calls_dict[idx]["function"]["arguments"] += arg_chunk
                        continue

                    # Handle content tokens stream chunk
                    content_chunk = content_chunk if content_chunk else None
                    if content_chunk:
                        if first_token:
                            first_token = False
                            # Update spinner to show generating state
                            if self._stream_spinner:
                                try:
                                    self._stream_spinner.set_label("Generating…")
                                except Exception:
                                    pass

                        full_reply += content_chunk
                        if current_assistant_msg:
                            current_assistant_msg.update_content(phase_prefix + full_reply)
                        self._follow_latest(chat_view)

                # Stream chunk finished - remove the streaming spinner
                if self._stream_spinner:
                    try:
                        await self._stream_spinner.remove()
                    except Exception:
                        pass
                    self._stream_spinner = None

                if self._stop_requested:
                    if full_reply:
                        self.messages.append({"role": "assistant", "content": full_reply})
                    if current_assistant_msg:
                        self._current_assistant_msg = None
                    self._is_generating = False
                    self._update_status_model()
                    break

                # End of stream chunk processing
                # If tool calls were made by model:
                if tool_calls_dict:
                    if self._stop_requested:
                        self._is_generating = False
                        if current_assistant_msg:
                            self._current_assistant_msg = None
                        self._update_status_model()
                        break

                    calls_list = list(tool_calls_dict.values())
                    self.messages.append({
                        "role": "assistant",
                        "content": full_reply or None,
                        "tool_calls": calls_list,
                    })

                    phase_allowed = self._phase_allowed_names(self._build_phase) if is_build else None

                    # Execute each tool call - tool cards mount BELOW the assistant message
                    for tc in calls_list:
                        fn_name = tc["function"]["name"]
                        raw_args_str = tc["function"]["arguments"]
                        try:
                            fn_args = json.loads(raw_args_str) if raw_args_str else {}
                        except Exception:
                            fn_args = {}

                        blocked_reason: Optional[str] = None
                        if phase_allowed is not None and fn_name not in phase_allowed:
                            blocked_reason = (
                                f"Error: '{fn_name}' is not available in the "
                                f"{phase_label(self._build_phase)} phase. Finish this phase "
                                "and the next phase will have the right tools."
                            )
                        if blocked_reason is None:
                            blocked_reason = self._discovery_guard(fn_name, fn_args)

                        if blocked_reason is not None:
                            tool_result = blocked_reason
                            await self._add_system_message(f"[yellow]{blocked_reason}[/yellow]")
                        else:
                            is_allowed, reason, req = check_tool_permission(fn_name, fn_args)

                            if req == "denied":
                                tool_result = f"Error: Tool execution denied by configuration scope. ({reason})"
                                if fn_name != "internet_search":
                                    await self._add_system_message(f"[red]Tool '{fn_name}' denied: {reason}[/red]")
                            elif req == "needs_confirmation":
                                confirmed, custom_reply = await self._ask_user_permission(fn_name, fn_args)
                                if confirmed:
                                    tool_result = self._run_tool_call(fn_name, fn_args, phase_allowed)
                                    await self._render_tool_step(fn_name, fn_args, tool_result)
                                else:
                                    if custom_reply:
                                        tool_result = f"User responded instead of approving tool: {custom_reply}"
                                        await self._add_system_message(f"Tool '{fn_name}' skipped. User responded: '{custom_reply}'")
                                    else:
                                        tool_result = "Tool execution rejected by user."
                                        await self._add_system_message(f"Tool '{fn_name}' was rejected by user.")
                            else:
                                tool_result = self._run_tool_call(fn_name, fn_args, phase_allowed)
                                await self._render_tool_step(fn_name, fn_args, tool_result)

                        if fn_name == "todo":
                            if str(fn_args.get("action", "")).strip().lower() in ("write", "update", "set", "rewrite"):
                                phase_todo_written = True
                            self._refresh_todos()
                            self._persist_todos()

                        if fn_name in META_TOOL_NAMES:
                            turn_tool_defs = self._activate_discovered_tools(
                                turn_tool_defs,
                                tool_result,
                                self._build_phase if is_build else None,
                            )
                            turn_tools = list(turn_tool_defs)

                        self.messages.append({
                            "role": "tool",
                            "tool_call_id": tc.get("id"),
                            "content": str(tool_result),
                        })

                    # Auto-save after each tool result
                    await self._auto_save_session()

                    # Update the assistant message to show "Synthesizing..." state.
                    # The spinner carries that label; never put Rich markup in an
                    # assistant message body because it renders as Markdown.
                    if current_assistant_msg:
                        current_assistant_msg.update_content(
                            phase_prefix + full_reply
                        )

                    # Show spinner for synthesis phase
                    self._stream_spinner = SpinnerThinking(color=self.assistant_color, label_text="Synthesizing…", id="active-stream-spinner")
                    await chat_view.mount(self._stream_spinner)
                    self._follow_latest(chat_view)

                    # Loop back to get model's interpretation of tool results
                    continue

                # Normal text completion (no tool calls)
                if (
                    is_build
                    and self._build_phase != "analyze"
                    and not phase_todo_written
                    and not phase_reminder_sent
                ):
                    phase_reminder_sent = True
                    phase_extra = (
                        BUILD_PHASE_PROMPTS.get(self._build_phase, "")
                        + "\n\nSTOP: call `todo(action='write', phase='"
                        + self._build_phase
                        + "', items=[...])` now. This phase cannot finish until you rewrite "
                        "the task list."
                    )
                    if current_assistant_msg:
                        # No Rich markup here: assistant bodies are Markdown.
                        current_assistant_msg.update_content(phase_prefix + full_reply)
                    self._stream_spinner = SpinnerThinking(
                        color=self.assistant_color,
                        label_text="Waiting for task list…",
                        id="active-stream-spinner",
                    )
                    await chat_view.mount(self._stream_spinner)
                    self._follow_latest(chat_view)
                    continue

                if first_token and not full_reply:
                    if current_assistant_msg:
                        current_assistant_msg.update_content(phase_prefix + "(empty response)")

                # Exactly one attribution line for a routed turn (see
                # _split_router_imprint: the textual footer was already stripped).
                imprint = self._imprint_line()
                if imprint and current_assistant_msg is not None:
                    try:
                        line = current_assistant_msg.query_one("#message-imprint-line", Static)
                        line.update(imprint)
                        line.styles.display = "block"
                    except Exception:
                        pass

                # Keep stored conversation history CLEAN for subagents/helpers:
                # strip the router attribution imprint so the suggestions generator
                # never sees "Response returned by ..." text and can never surface
                # it as a suggestion option. The full reply (with badge) stays on screen.
                from phantombox.subagents import clean_message_for_subagent
                self.messages.append({"role": "assistant", "content": clean_message_for_subagent(full_reply)})

                # Auto-save after assistant response
                await self._auto_save_session()

                # Analyze only advances when it opened the task ledger. With no
                # todo write the assistant asked for a concrete instruction, so
                # this is the final reply for the turn; do not start planning.
                analyze_declined = (
                    is_build
                    and self._build_phase == "analyze"
                    and not phase_todo_written
                )

                # Hand the turn to the next Plan & Build phase.
                if is_build and not analyze_declined and phase_index < len(phase_order) - 1:
                    self._current_assistant_msg = None
                    phase_index += 1
                    self._build_phase = phase_order[phase_index]
                    phase_extra = BUILD_PHASE_PROMPTS.get(self._build_phase, "")
                    phase_prefix = f"**{phase_label(self._build_phase)} phase**\n\n"
                    phase_todo_written = False
                    phase_reminder_sent = False
                    self._search_signatures = set()
                    self._skill_search_signatures = set()
                    self._all_tools_used = False
                    todo_store.clear_todos(self._todo_scope())
                    todo_store.set_phase(self._todo_scope(), self._build_phase)
                    self.todos = []
                    self._persist_todos()
                    self._update_todo_tag()
                    turn_tool_defs = self._filter_tool_defs_for_phase(turn_tool_defs, self._build_phase)
                    turn_tools = list(turn_tool_defs)

                    current_assistant_msg = ChatMessage(
                        self.assistant_name,
                        phase_prefix,
                        "assistant",
                        sender_color=self.assistant_color,
                    )
                    await chat_view.mount(current_assistant_msg)
                    self._current_assistant_msg = current_assistant_msg
                    first_token = True
                    full_reply = ""
                    self._stream_spinner = SpinnerThinking(
                        color=self.assistant_color,
                        label_text="Thinking…",
                        id="active-stream-spinner",
                    )
                    await chat_view.mount(self._stream_spinner)
                    self._follow_latest(chat_view)
                    continue

                self._is_generating = False
                self._current_assistant_msg = None
                self._update_status_model()

                # If in phantombox/subagents mode or session subagent active, ensure session_subagent is active
                if self.model_name in ("phantombox/subagents", "subagents") and not self.session_subagent:
                    self.session_subagent = "subagent1"

                # If a subagent is active in this session, trigger automated helper scripts (e.g. suggestions)
                if self.session_subagent and not self._stop_requested:
                    from phantombox.subagents import get_subagent, run_subagent_task
                    agent_info = get_subagent(self.session_subagent)
                    if agent_info and "suggestions" in agent_info.get("scripts", []):
                        try:
                            sugg_prompt = (
                                "Based on the assistant's previous answer and conversation context, "
                                "provide 2 or 3 quick, natural follow-up response suggestions that the user might want to ask next. "
                                "Output ONLY the suggestions, one per line, starting with a bullet."
                            )
                            raw_suggestions = await run_subagent_task(
                                self.session_subagent,
                                sugg_prompt,
                                context_messages=self.messages,
                                local_port=self.port,
                            )

                            # Check if the subagent response is an error or invalid
                            lower_raw = (raw_suggestions or "").lower().strip()
                            is_error = (
                                not raw_suggestions
                                or "error" in lower_raw
                                or "usage limit" in lower_raw
                                or "quota" in lower_raw
                                or "rate limit" in lower_raw
                                or "unauthorized" in lower_raw
                                or "401" in lower_raw
                                or "429" in lower_raw
                                or "exception" in lower_raw
                            )

                            if is_error:
                                # Do NOT display the raw error or broken suggestions widget.
                                # Instead, display a clean system notice guiding the user how to disable or fix it.
                                await self._add_system_message(
                                    f"[dim yellow]It appears your subagent [bold]{self.session_subagent}[/bold] is returning an invalid response, "
                                    f"you can turn it off using [cyan]/subagents auto off[/cyan][/dim yellow]"
                                )
                            else:
                                from phantombox.subagents import sanitize_suggestion_line
                                valid_items = []
                                for line in raw_suggestions.splitlines():
                                    cleaned_item = sanitize_suggestion_line(line)
                                    if cleaned_item and len(cleaned_item) > 2:
                                        valid_items.append(cleaned_item)
                                valid_items = valid_items[:4]
                                if valid_items:
                                    sugg_widget = SuggestionsRow(self.session_subagent, valid_items)
                                    await chat_view.mount(sugg_widget)
                                    self._follow_latest(chat_view)
                        except Exception:
                            await self._add_system_message(
                                f"[dim yellow]It appears your subagent [bold]{self.session_subagent}[/bold] is returning an invalid response, "
                                f"you can turn it off using [cyan]/subagents auto off[/cyan][/dim yellow]"
                            )

                break

            except Exception as e:
                if (
                    turn_tools
                    and not tools_retry_done
                    and first_token
                    and not full_reply
                    and _looks_like_tool_payload_error(e)
                ):
                    # Unknown-capability endpoints get one chance with schemas.
                    # If the endpoint rejects them, drop tools and retry once so
                    # the turn still produces an answer instead of a hard error.
                    tools_retry_done = True
                    turn_tools = []
                    tools_note = _TOOLS_UNAVAILABLE_NOTE
                    is_build = False
                    phase_extra = ""
                    phase_prefix = ""
                    await self._add_system_message(
                        "[yellow]The endpoint rejected the tool schemas; retrying this turn without tools.[/yellow]"
                    )
                    continue

                self._is_generating = False
                # Clean up spinner
                if self._stream_spinner:
                    try:
                        await self._stream_spinner.remove()
                    except Exception:
                        pass
                    self._stream_spinner = None
                # Errors are not assistant replies. Drop an empty assistant
                # bubble; keep a partial answer if one was already streamed.
                # The error itself is shown as a system row only.
                if current_assistant_msg and not full_reply:
                    try:
                        await current_assistant_msg.remove()
                    except Exception:
                        pass
                self._current_assistant_msg = None
                # Move pinned user message to chat history even on error
                await self._finalize_pinned_message()
                if not self._stop_requested:
                    await self._add_system_message(f"[red]Error communicating with model: {e}[/red]")
                break

        self._is_generating = False
        self._current_assistant_msg = None
        self._build_phase = ""
        try:
            todo_store.set_phase(self._todo_scope(), "")
            self.todos = todo_store.get_items(self._todo_scope())
            self._persist_todos()
        except Exception:
            pass
        self._update_status_model()

        # Move pinned user message to chat history
        await self._finalize_pinned_message()

        # Clean up any leftover spinner
        if self._stream_spinner:
            try:
                await self._stream_spinner.remove()
            except Exception:
                pass
            self._stream_spinner = None

        # Model-driven tool loops (max_tool_loops is only a runaway guard): if the
        # guard tripped while the last message is still a tool result, run ONE
        # final synthesis call so the user always receives an actual answer.
        if loop_count >= max_tool_loops and self.messages and self.messages[-1].get("role") == "tool" and not self._stop_requested:
            try:
                # Mount a temporary synthesis message (will be replaced by actual content)
                synthesis_msg = ChatMessage(
                    self.assistant_name,
                    "",
                    "assistant",
                    sender_color=self.assistant_color,
                )
                await chat_view.mount(synthesis_msg)
                self._stream_spinner = SpinnerThinking(color=self.assistant_color, label_text="Synthesizing…", id="active-stream-spinner")
                await chat_view.mount(self._stream_spinner)
                self._follow_latest(chat_view)

                full_reply = ""
                first_token = True
                tool_calls_dict: Dict[int, Dict[str, Any]] = {}

                # stream_chat_deltas is imported at module level; do NOT re-import
                # it here — a function-local import would shadow the global name
                # for the entire function scope and raise UnboundLocalError in
                # the main streaming loop above.
                async for delta in stream_chat_deltas(
                    model_identifier=self.model_name,
                    local_port=self.port,
                    messages=self.messages,
                    tools=turn_tools,
                ):
                    # Safety-guard synthesis stays pure text: any further tool
                    # calls are dropped here (this branch only runs when the
                    # runaway guard tripped, never in normal model-driven flow).
                    if delta.get("tool_calls"):
                        continue
                    content = delta.get("content")
                    if not content:
                        continue
                    if first_token:
                        first_token = False
                    full_reply += content
                    if synthesis_msg:
                        synthesis_msg.update_content(full_reply)
                    self._follow_latest(chat_view)

                if not full_reply:
                    if first_token:
                        synthesis_msg.update_content("(empty response)")

                from phantombox.subagents import clean_message_for_subagent
                self.messages.append({"role": "assistant", "content": clean_message_for_subagent(full_reply)})
            except Exception:
                pass
            finally:
                if self._stream_spinner:
                    try:
                        await self._stream_spinner.remove()
                    except Exception:
                        pass
                    self._stream_spinner = None

    async def _ask_user_permission(self, fn_name: str, fn_args: Dict[str, Any]) -> tuple[bool, str]:
        """Prompt user in chat log and await yes/y/no/n or a custom reply."""
        from phantombox.tools import describe_tool_call

        args_repr = json.dumps(fn_args, indent=2)
        header = (
            f"The assistant wants to execute tool [bold {self.theme_color}]{fn_name}[/bold {self.theme_color}] "
            f"in phantombox-dir with arguments:\n"
        )

        confirm_text = (
            f"{header}"
            f"[dim]{args_repr}[/dim]\n"
            f"Allow execution? Type [bold green]y[/bold green] / [bold green]yes[/bold green] to allow, "
            f"[bold red]n[/bold red] / [bold red]no[/bold red] to reject, or type a custom command."
        )
        await self._add_system_message(confirm_text)

        # Wait for the user to submit an input. Pressing Esc rejects the tool
        # instead of leaving the generation blocked on a prompt nobody answered.
        user_input_str = await self._await_prompt_answer(fn_name)
        if user_input_str == _PROMPT_CANCELLED:
            return False, ""
        clean_input = user_input_str.strip().lower()

        if clean_input in ("y", "yes"):
            return True, ""
        elif clean_input in ("n", "no"):
            return False, ""
        else:
            # Custom text entered by user
            return False, user_input_str


def run_chat(model_name: Optional[str] = None) -> None:
    running = list_running()

    if model_name:
        p_info, _ = parse_model_identifier(model_name)
        if p_info:
            # Remote cloud model
            app = PhantomChat(model_name, 8080)
            app.run()
            return

        if model_name in running:
            port = running[model_name]["port"]
            app = PhantomChat(model_name, port)
            app.run()
            return

        # Attempt to auto-start local model
        from phantombox.runtime import start_model
        used_ports = [info.get("port", 8080) for info in running.values()]
        new_port = 8080
        while new_port in used_ports:
            new_port += 1
        success = start_model(model_name, port=new_port)
        if success:
            running = list_running()
            if model_name in running:
                app = PhantomChat(model_name, running[model_name]["port"])
                app.run()
                return

        # If not startable, open chat with model_name anyway or prompt
        app = PhantomChat(model_name, 8080)
        app.run()
        return

    # No model specified -> pick any running local model, or default to '(no model selected)'
    if running:
        default_model = next(iter(running.keys()))
        port = running[default_model]["port"]
        app = PhantomChat(default_model, port)
        app.run()
    else:
        app = PhantomChat("(no model selected)", 8080)
        app.run()
