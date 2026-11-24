"""Headless smoke test for the reworked step cards (inline diff, no side panel).

Exercises:
  1. File ToolActionCard renders collapsed (arrow, title).
  2. Click header -> expands: body (diff) becomes visible.
  3. Shell card shows only the command (no output dump).
  4. Other tool cards show step name + detail.
"""
import asyncio
import sys

sys.path.insert(0, "src")

from textual.app import App
from textual.widgets import Static

from phantombox.chat import ToolActionCard, build_diff_rich
from phantombox.tools import compute_unified_diff


def txt(widget) -> str:
    """Plain text of a Static's rendered content (Textual >=8 API)."""
    r = widget.render()
    if hasattr(r, "text"):
        return getattr(r, "text")
    if hasattr(r, "plain"):
        return getattr(r, "plain")
    return str(r)


class T(App):
    pass


async def test_file_card():
    """Test file card with diff."""
    app = T()
    async with app.run_test(size=(120, 40)) as pilot:
        diff = compute_unified_diff(
            "alpha\nold line\ngamma\n",
            "alpha\nNEW line\ngamma\nplus one more\n",
        )
        action = {
            "op": "edit",
            "path": "demo.txt",
            "abs_path": "C:/x/demo.txt",
            "diff": diff,
            "added": 2,
            "removed": 1,
        }
        card = ToolActionCard(
            "[#eab308 bold]\u270e Edited file[/#eab308 bold] \u00b7 demo.txt",
            build_diff_rich(diff, max_lines=12),
            kind="file",
            action=action,
        )
        await app.mount(card)
        await pilot.pause()

        arrow = card.query_one(".tool-card-arrow", Static)
        body = card.query_one(".tool-card-body", Static)
        assert txt(arrow) == "\u25b8", f"collapsed arrow should be ▸, got {txt(arrow)!r}"
        assert body.display is False, "body should start collapsed"

        await pilot.click(".tool-card-head")
        await pilot.pause()
        assert txt(arrow) == "\u25be", f"expanded arrow should be ▾, got {txt(arrow)!r}"
        assert body.display is True, "body should expand after click"
        body_text = txt(body)
        assert "NEW line" in body_text, f"diff should be visible in body: {body_text[:100]}"
        meta_elements = list(card.query(".tool-card-meta"))
        assert len(meta_elements) == 0, "no meta element should exist for file cards"
        print("✓ File card test passed")


async def test_shell_card():
    """Test shell card shows only command."""
    app = T()
    async with app.run_test(size=(120, 40)) as pilot:
        shell = ToolActionCard(
            "[#388bfd bold]\u2318 Used Shell[/#388bfd bold] \u00b7 [#e6edf3]npm test[/#e6edf3]",
            "[#8b949e]worked in phantombox-dir$[/#8b949e] npm test",
            kind="command",
        )
        await app.mount(shell)
        await pilot.pause()
        shell_body = txt(shell.query_one(".tool-card-body", Static))
        assert "npm test" in shell_body
        assert "PASS" not in shell_body, "shell card must not dump output"
        print("✓ Shell card test passed")


async def test_other_tool_card():
    """Test other tool card (read_file, etc.) - just title, no body."""
    app = T()
    async with app.run_test(size=(120, 40)) as pilot:
        other = ToolActionCard("Read file · src/main.py", "", kind="tool")
        await app.mount(other)
        await pilot.pause()
        other_arrow = other.query_one(".tool-card-arrow", Static)
        other_body = other.query_one(".tool-card-body", Static)
        assert txt(other_arrow) == "\u25b8"
        assert other_body.display is False
        await pilot.click(".tool-card-head")
        await pilot.pause()
        assert other_body.display is True, f"body display={other_body.display}"
        assert txt(other_arrow) == "\u25be"
        assert txt(other_body) == ""
        print("✓ Other tool card test passed")


async def main():
    await test_file_card()
    await test_shell_card()
    await test_other_tool_card()
    print("HEADLESS UI SMOKE TEST PASSED")


asyncio.run(main())