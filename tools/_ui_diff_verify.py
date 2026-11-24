"""Verify the file-action diff plumbing and chat UI widgets end to end."""
import sys

sys.path.insert(0, "src")

from phantombox.tools import compute_unified_diff, execute_tool, get_last_file_action

# 1. edit_file produces a real +/- diff record
r1 = execute_tool("create_file", {"path": "demo.txt", "content": "alpha\nbeta\ngamma\n"})
print("create:", r1)
a = get_last_file_action()
assert a.get("op") == "create" and a["added"] == 3, a
assert all(e["type"] == "add" for e in a["diff"]), a

r2 = execute_tool("edit_file", {"path": "demo.txt", "old_text": "beta", "new_text": "BETA-EDITED"})
print("edit:", r2)
a = get_last_file_action()
assert a.get("op") == "edit", a
types = [e["type"] for e in a["diff"]]
assert "del" in types and "add" in types, a
assert a["added"] == 1 and a["removed"] == 1, a

# 2. delete records removal of every line
execute_tool("delete_file", {"path": "demo.txt"})
a = get_last_file_action()
assert a.get("op") == "delete" and a["removed"] == 3, a
assert a.get("abs_path"), a

# 3. chat.py imports + widget construction
from phantombox.chat import DiffViewerModal, ToolActionCard, build_diff_rich  # noqa: E402

markup = build_diff_rich(a["diff"])
assert "#f85149" in markup and "#3fb950" not in markup, markup  # all-removal diff: red lines only

card = ToolActionCard("  ✎ Edited: demo.txt", markup, kind="file", action=a)
assert card.kind == "file"

modal = DiffViewerModal(a)
assert modal is not None

# mixed diff renders both colors
mixed = [
    {"type": "del", "line": "old", "no_before": 1, "no_after": None},
    {"type": "add", "line": "new", "no_before": None, "no_after": 1},
    {"type": "ctx", "line": "same", "no_before": 2, "no_after": 2},
]
m2 = build_diff_rich(mixed)
assert "#3fb950" in m2 and "#f85149" in m2 and "#6e7681" in m2

print("ALL UI DIFF CHECKS PASSED")
