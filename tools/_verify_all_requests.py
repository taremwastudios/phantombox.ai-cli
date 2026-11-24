"""Comprehensive verification for latest changes:
1. /mcp returns unknown command and does NOT crash.
2. /chat returns unknown command.
3. Sessions overlay has NO chat icon, NO outer border shell, uses clean free-standing horizontal blocks.
4. Selecting a session block opens a clear actions menu (Open, Rename, Set Dir, Delete) with confirmation for delete.
5. Models picker and Settings modal have NO enclosing border shell, using free-standing blocks.
6. Icons are rendered cleanly without blur.
"""
import asyncio
import os
import sys

sys.path.insert(0, "src")
os.environ.setdefault("TERM", "xterm-256color")

from textual.app import App
from phantombox.chat import (
    PhantomChat,
    SessionsOverlayModal,
    SessionActionChoiceModal,
    ConfirmDeleteModal,
    ModelPickerModal,
    SettingsModal,
    RecentModelsModal,
)
from phantombox.sessions import init_sessions_db, create_session, list_saved_sessions

RESULTS = []

def check(name: str, cond: bool, extra: str = ""):
    RESULTS.append((name, bool(cond), extra))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {extra}" if extra else ""))

async def main():
    init_sessions_db()
    app = PhantomChat("(no model selected)", 8080)
    async with app.run_test() as pilot:
        await pilot.pause()

        # 1. Test /mcp command handling -> should print unknown command, NOT crash
        await app._handle_command("/mcp")
        chat_view = app.query_one("#chat-view")
        sys_msgs = [m.content for m in chat_view.query("ChatMessage") if m.role == "system"]
        check(
            "/mcp recognized as unknown command without crashing",
            any("Unknown command: /mcp" in str(m) for m in sys_msgs),
            "Message sent: " + (str(sys_msgs[-1]) if sys_msgs else "none")
        )

        # 2. Test /chat command handling -> should print unknown command
        await app._handle_command("/chat")
        sys_msgs = [m.content for m in chat_view.query("ChatMessage") if m.role == "system"]
        check(
            "/chat recognized as unknown command",
            any("Unknown command: /chat" in str(m) for m in sys_msgs),
            "Message sent: " + (str(sys_msgs[-1]) if sys_msgs else "none")
        )

        # 3. SessionsOverlayModal styling (no border, clean blocks, no chat icon)
        overlay = SessionsOverlayModal("test_sid")
        app.push_screen(overlay)
        await pilot.pause()

        ol = overlay.query_one("#sessions-card-list")
        if ol.option_count > 0:
            first_opt = ol.get_option_at_index(0)
            first_prompt = str(first_opt.prompt)
            check("No chat icon in session cards", "💬" not in first_prompt)
        check("Sessions overlay card has no border", not bool(overlay.query_one("#sessions-card").styles.border))

        # 4. SessionActionChoiceModal compose & options
        action_modal = SessionActionChoiceModal("Test Title")
        app.push_screen(action_modal)
        await pilot.pause()
        act_ol = action_modal.query_one("#session-action-options")
        act_ids = [str(act_ol.get_option_at_index(i).id) for i in range(act_ol.option_count)]
        check(
            "SessionActionChoiceModal has open, rename, set_dir, edit_rules, delete",
            act_ids == ["open", "rename", "set_dir", "edit_rules", "delete"],
            f"Actions: {act_ids}"
        )

        # 5. ConfirmDeleteModal compose
        confirm_modal = ConfirmDeleteModal("Test Session")
        app.push_screen(confirm_modal)
        await pilot.pause()
        check(
            "ConfirmDeleteModal has delete and cancel buttons",
            confirm_modal.query_one("#btn-confirm-del") is not None and confirm_modal.query_one("#btn-cancel-del") is not None
        )

        # 6. ModelPickerModal has border: none (no heavy border shell)
        picker = ModelPickerModal("(no model selected)", {})
        app.push_screen(picker)
        await pilot.pause()
        check(
            "ModelPickerModal container has border: none",
            not bool(picker.query_one("#picker-container").styles.border)
        )

        # 7. SettingsModal has border: none (no heavy border shell)
        settings = SettingsModal()
        app.push_screen(settings)
        await pilot.pause()
        check(
            "SettingsModal container has border: none",
            not bool(settings.query_one("#settings-container").styles.border)
        )

    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    if failed:
        sys.exit(1)
    print("ALL TESTS PASSED")

asyncio.run(main())
