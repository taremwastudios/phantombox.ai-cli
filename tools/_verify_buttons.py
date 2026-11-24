"""Headless INTERACTION test: actually press the top-nav buttons like a user.

Regression test for:
- AttributeError: '_switch_to_welcome' missing when pressing "+ New session".
- NameError: 'Path' not defined when pressing the sessions toggle arrow.
"""
import asyncio
import os
import sys

sys.path.insert(0, "src")
os.environ.setdefault("TERM", "xterm-256color")


async def main() -> None:
    from textual.app import App
    from phantombox.chat import PhantomChat

    failures = []

    app = PhantomChat("(no model selected)", 8080)
    async with app.run_test() as pilot:
        await pilot.pause()

        # --- Press "+ New session" -------------------------------------
        app.query_one("#btn-new-session").press()
        await pilot.pause()
        try:
            assert app.current_session_id, "no session id created"
            print("[PASS] + New session pressed: no AttributeError, session created")
        except Exception as e:
            failures.append(f"new-session: {type(e).__name__}: {e}")

        # --- Press the sessions toggle arrow ----------------------------
        app.query_one("#btn-toggle-sessions").press()
        await pilot.pause()
        try:
            screen = app.screen
            name = type(screen).__name__
            assert name == "SessionsOverlayModal", f"unexpected screen {name}"
            print("[PASS] toggle arrow pressed: SessionsOverlayModal opened")
            # Options actually listed?
            ol = screen.query_one("#sessions-card-list")
            assert ol.option_count >= 1, "overlay empty"
            print(f"[PASS] overlay lists {ol.option_count} session block(s)")
        except Exception as e:
            failures.append(f"sessions-overlay: {type(e).__name__}: {e}")

        # --- Top bar rendered without NameError -------------------------
        try:
            lbl = app.query_one("#top-session-tag")
            text = lbl._content if hasattr(lbl, "_content") else str(lbl)
            assert text is not None
            print(f"[PASS] top bar text: {text!r}")
        except Exception as e:
            failures.append(f"top-bar: {type(e).__name__}: {e}")

        # --- Escape out and re-press new session ------------------------
        await pilot.press("escape")
        await pilot.pause()
        app.query_one("#btn-new-session").press()
        await pilot.pause()
        try:
            assert app.in_welcome_mode, "did not return to welcome mode"
            print("[PASS] second + New session: welcome mode restored")
        except Exception as e:
            failures.append(f"second-new-session: {type(e).__name__}: {e}")

    if failures:
        print("\nFAILURES:")
        for f in failures:
            print(" -", f)
        sys.exit(1)
    print("\nALL INTERACTION TESTS PASSED")


asyncio.run(main())
